"""Sample isolation, ranking, queue recovery, and synthetic media regression checks."""

from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import json
import os
import shutil
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest

from greenlight_workflow.advisory_lock import AdvisoryLockConnectionLost
from greenlight_workflow.artifact_store import canonical_json
from greenlight_workflow.config import Settings
from greenlight_workflow.main import create_app
from greenlight_workflow.media_process import run_media_command
from greenlight_workflow.rendering import RenderingService
from greenlight_workflow.runtime import WorkflowRuntime
from greenlight_workflow.sample_repository import SampleRepository
from greenlight_workflow.sample_selection import SampleSelector, action_windows, overlap
from greenlight_workflow.samples import SampleRequest, SampleService, selection_cache_key
from greenlight_workflow.selection import AnalysisRetryableError, AnalysisService, _render_config
from greenlight_workflow.workflow_errors import WorkflowDeferredError


def configuration(settings: Settings) -> dict[str, Any]:
    values = WorkflowRuntime(settings).materialize_configuration({})
    values.update(
        clipPolicyVersion=2,
        mediaPolicyVersion=2,
        framingPolicyVersion=3,
        effectsPolicyVersion=2,
        metadataPolicyVersion=1,
        brandingPolicyVersion=1,
        metadataModel="test-model",
    )
    values["selection"].update(minDurationMs=1000, maxDurationMs=5000)
    return values


@pytest.fixture
def setup(tmp_path: Path) -> tuple[SampleService, dict[str, Any], Any]:
    settings = Settings(source_root=tmp_path / "sources", work_root=tmp_path / "work")
    source = {
        "id": uuid4(),
        "original_path": "fixture.mp4",
        "content_hash": "a" * 64,
        "file_size_bytes": 1024,
        "technical_metadata": {},
    }
    repo = SimpleNamespace(
        get_source=AsyncMock(return_value=source),
        get_sample_candidate=AsyncMock(return_value=None),
        find_cached_transcript=AsyncMock(return_value=None),
    )
    return SampleService(settings, repo), configuration(settings), repo


def request(config: dict[str, Any], source_id: UUID, **kwargs: Any) -> SampleRequest:
    return SampleRequest(source_id=source_id, mode="auto", configuration=config, **kwargs)


def test_visual_windows_find_later_action_and_respect_coverage() -> None:
    scores = [0.0] * 60 + [12.0] * 20 + [0.0] * 40
    windows = action_windows(
        scores, start_ms=7000, end_ms=67000, min_duration_ms=5000, max_duration_ms=10000
    )
    assert windows[0]["startMs"] >= 32000
    assert windows[0]["motionScore"] > 0
    assert all(7000 <= window["startMs"] < window["endMs"] <= 67000 for window in windows)
    assert all(5000 <= row["endMs"] - row["startMs"] <= 10000 for row in windows)
    assert all(
        overlap(left, right) < 0.5 for i, left in enumerate(windows) for right in windows[i + 1 :]
    )
    assert (
        action_windows(scores, start_ms=0, end_ms=500, min_duration_ms=1000, max_duration_ms=2000)
        == []
    )


def test_selection_cache_reuses_cosmetic_changes_but_invalidates_upstream(setup) -> None:
    service, config, repo = setup
    source = repo.get_source.return_value
    original = selection_cache_key(source, config)
    changed = copy.deepcopy(config)
    changed["rendering"].update(
        colorFilter="warm",
        audioPitchSemitones=1,
        framingMode="center_crop",
        titleBannerEnabled=True,
    )
    assert selection_cache_key(source, changed) == original
    changed["selection"]["model"] = "another-model"
    assert selection_cache_key(source, changed) != original


async def test_queue_is_durable_and_does_not_save_production_settings(setup) -> None:
    service, config, repo = setup
    snapshot = copy.deepcopy(config)
    result = await service.create(request(config, repo.get_source.return_value["id"]), config)
    assert result["status"] == "queued"
    assert "configuration" not in result
    assert config == snapshot
    restarted = SampleService(service.settings, repo)
    assert restarted.next_job()["id"] == result["id"]
    restarted.next_job()["configuration"]["rendering"]["colorFilter"] = "warm"
    assert service.next_job()["configuration"]["rendering"]["colorFilter"] == "none"


async def test_existing_clip_must_belong_to_source(setup) -> None:
    service, config, repo = setup
    body = SampleRequest(
        source_id=repo.get_source.return_value["id"],
        mode="existing",
        candidate_id=uuid4(),
        configuration=config,
    )
    with pytest.raises(ValueError, match="belong"):
        await service.create(body, config)
    assert service.next_job() is None


@pytest.mark.parametrize("lose_lock", [False, True])
async def test_samples_use_the_global_processing_fence(setup, lose_lock) -> None:
    service, _config, _repo = setup
    runtime = WorkflowRuntime(service.settings)
    connection = object()
    job = {"id": "sample"}

    @asynccontextmanager
    async def acquire():
        yield 42

    async def guarded(operation):
        if lose_lock:
            operation.close()
            raise AdvisoryLockConnectionLost("Disconnected")
        return await operation

    runtime.lock = SimpleNamespace(
        acquire=acquire, connection=connection, run_guarded=guarded, ensure_held=AsyncMock()
    )
    runtime.samples = SimpleNamespace(next_job=lambda: job, run=AsyncMock())
    runtime._prepare_lock_handoff = AsyncMock()
    runtime.repository = SimpleNamespace(
        is_global_paused=AsyncMock(return_value=False),
        claim_operation=AsyncMock(),
        clear_operation=AsyncMock(),
    )
    if lose_lock:
        with pytest.raises(AdvisoryLockConnectionLost):
            await runtime._run_one_if_available()
        runtime.repository.clear_operation.assert_not_called()
    else:
        assert await runtime._run_one_if_available()
        runtime.samples.run.assert_awaited_once_with(job, 42, runtime.repository.is_global_paused)
        runtime.repository.clear_operation.assert_awaited_once_with(42, connection)
    runtime.repository.claim_operation.assert_awaited_once_with("sample_render", 42, connection)


async def test_pause_cancels_work_and_leaves_recoverable_job(setup) -> None:
    service, config, repo = setup
    await service.create(request(config, repo.get_source.return_value["id"]), config)
    job = service.next_job()
    entered = asyncio.Event()
    cancelled = asyncio.Event()

    async def generate(*_args: Any) -> None:
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    async def paused() -> bool:
        await entered.wait()
        return True

    service._generate = generate
    await service.run(job, 12, paused)
    assert cancelled.is_set()
    assert service.read(UUID(job["id"]))["status"] == "queued"
    assert not job["video_available"]


async def test_failure_is_visible_and_not_marked_complete(setup) -> None:
    service, config, repo = setup
    await service.create(request(config, repo.get_source.return_value["id"]), config)
    job = service.next_job()
    service._generate = AsyncMock(side_effect=ValueError("Model does not accept image inputs"))
    await service.run(job, 1, AsyncMock(return_value=False))
    result = service.public(service.read(UUID(job["id"])))
    assert result["status"] == "failed"
    assert "image inputs" in result["error"]
    assert result["videoAvailable"] is False


@pytest.mark.parametrize("error_type", [WorkflowDeferredError, AnalysisRetryableError])
async def test_transient_sample_failure_retries_after_restart_without_blocking_queue(
    setup, monkeypatch, error_type
) -> None:
    service, config, repo = setup
    now = datetime(2026, 10, 11, tzinfo=UTC)
    monkeypatch.setattr("greenlight_workflow.samples.datetime", SimpleNamespace(now=lambda _: now))
    sample = await service.create(request(config, repo.get_source.return_value["id"]), config)
    job = service.next_job()
    service._generate = AsyncMock(side_effect=error_type("Temporary endpoint failure", 30))
    await service.run(job, 1, AsyncMock(return_value=False))
    assert job["status"] == "queued"
    assert job["error"] is None
    assert "retry" in job["stage"].lower()
    assert job["video_available"] is False

    restarted = SampleService(service.settings, repo)
    assert restarted.next_job() is None
    now += timedelta(seconds=1)
    other = await restarted.create(request(config, repo.get_source.return_value["id"]), config)
    assert restarted.next_job()["id"] == other["id"]
    now += timedelta(seconds=29)
    ready = restarted.next_job()
    assert ready["id"] == sample["id"]
    restarted._generate = AsyncMock()
    await restarted.run(ready, 2, AsyncMock(return_value=False))
    assert ready["status"] == "completed"
    assert ready["video_available"] is True


async def test_transient_sample_retries_are_bounded_across_restarts(setup, monkeypatch) -> None:
    service, config, repo = setup
    now = datetime(2026, 10, 11, tzinfo=UTC)
    monkeypatch.setattr("greenlight_workflow.samples.datetime", SimpleNamespace(now=lambda _: now))
    await service.create(request(config, repo.get_source.return_value["id"]), config)
    for attempt in range(4):
        service = SampleService(service.settings, repo)
        job = service.next_job()
        assert job is not None
        service._generate = AsyncMock(
            side_effect=WorkflowDeferredError(
                "Endpoint review returned no valid decision; retry", 5
            )
        )
        await service.run(job, attempt + 1, AsyncMock(return_value=False))
        assert job["status"] == ("queued" if attempt < 3 else "failed")
        now += timedelta(minutes=1)
    assert "after 3 automatic retries" in job["error"]
    assert not job["video_available"]
    assert service.next_job() is None


async def test_scratch_adapter_has_no_production_mutation_fallback(setup) -> None:
    service, config, repo = setup
    adapter = SampleRepository(
        repo, service.production_store, service.store, repo.get_source.return_value, config, "test"
    )
    assert not hasattr(adapter.processing_repository(), "create_run")
    assert not hasattr(adapter.processing_repository(), "request_action")
    assert not hasattr(adapter.processing_repository(), "persist_publication")
    await adapter.persist_processing_artifact(
        artifact_type="selection_response",
        artifact_path="a",
        checksum="b",
        configuration_hash="c",
        metadata={"chunkOrdinal": 3},
    )
    assert await adapter.find_processing_artifact(
        uuid4(), "selection_response", "c", chunk_ordinal=3
    )
    assert (
        await adapter.find_processing_artifact(uuid4(), "selection_response", "c", chunk_ordinal=4)
        is None
    )


async def test_sample_artifact_list_keeps_latest_response_for_each_chunk(setup) -> None:
    service, config, repo = setup
    adapter = SampleRepository(
        repo, service.production_store, service.store, repo.get_source.return_value, config, "test"
    )
    for ordinal, path, artifact_type, config_hash in (
        (2, "old-two", "selection_response", "analysis"),
        (0, "zero", "selection_response", "analysis"),
        (2, "new-two", "selection_response", "analysis"),
        (1, "one", "selection_response", "analysis"),
        (0, "other-config", "selection_response", "other-analysis"),
        (0, "other-type", "endpoint_review", "analysis"),
    ):
        await adapter.persist_processing_artifact(
            artifact_type=artifact_type,
            artifact_path=path,
            checksum="a" * 64,
            configuration_hash=config_hash,
            metadata={"chunkOrdinal": ordinal},
        )
    rows = await adapter.list_processing_artifacts(uuid4(), "selection_response", "analysis")
    assert [row["path"] for row in rows] == ["zero", "one", "new-two"]


async def test_sample_analysis_recovers_replaced_chunk_response_after_restart(setup) -> None:
    service, config, repo = setup
    source = repo.get_source.return_value
    source["technical_metadata"] = {
        "primaryVideoStreamIndex": 0,
        "timelineOriginMs": 0,
        "durationMs": 10000,
        "streams": [{"index": 0, "startTimeMs": 0, "durationMs": 10000}],
    }
    adapter = SampleRepository(
        repo, service.production_store, service.store, source, config, "recovery"
    )
    path, checksum = service.store.write_content_addressed(
        service.store.root / "sources" / str(source["id"]),
        canonical_json(
            {
                "words": [
                    {"index": i, "text": "Word.", "startMs": i * 500, "endMs": i * 500 + 400}
                    for i in range(20)
                ]
            }
        ),
        ".json",
    )
    transcript_id = await adapter.persist_transcript(
        source_id=source["id"],
        configuration_hash="transcript",
        artifact_path=service.store.relative(path),
        checksum=checksum,
    )
    client = SimpleNamespace(
        select=AsyncMock(
            side_effect=[
                {"response": {"id": "first"}, "structuredOutput": {"candidates": []}},
                {"response": {"id": "replacement"}, "structuredOutput": {"candidates": []}},
            ]
        )
    )
    analysis = AnalysisService(
        service.sample_settings, adapter.processing_repository(), client=client
    )
    state = {
        "workflow_run_id": str(uuid4()),
        "source_id": str(source["id"]),
        "transcript_id": str(transcript_id),
    }
    state.update(await analysis.prepare_chunks(state, 1))
    state.update(await analysis.analyze_chunk(state, 1))
    old_response = await adapter.find_processing_artifact(
        UUID(state["workflow_run_id"]),
        "selection_response",
        state["analysis_configuration_hash"],
        chunk_ordinal=0,
    )
    old_path = service.store.resolve(old_response["path"])
    old_path.write_bytes(old_path.read_bytes() + b"\n")  # Trigger checksum-based regeneration.
    state["transcript_chunk_cursor"] = 0
    state.update(await analysis.analyze_chunk(state, 1))
    assert client.select.await_count == 2

    # Reopen the durable catalog, as a replacement worker or later sample would.
    restarted = SampleRepository(
        repo, service.production_store, service.store, source, config, "recovery"
    )
    analysis = AnalysisService(
        service.sample_settings, restarted.processing_repository(), client=client
    )
    state["transcript_chunk_cursor"] = 0
    state.update(await analysis.analyze_chunk(state, 2))
    result = await analysis.finalize_candidates(state, 2)
    assert result["selection_finalized"] is True
    assert client.select.await_count == 2


async def test_final_quality_sample_uses_preview_registration_path(setup) -> None:
    service, config, _repo = setup
    renderer = RenderingService(service.sample_settings, None)
    renderer._render_candidate = AsyncMock()
    render_config = _render_config(config, service.sample_settings)
    candidate = {"render_configuration": render_config}
    await renderer.render_sample(
        run_id=uuid4(),
        source_id=uuid4(),
        execution_fence=1,
        candidate=candidate,
        final_quality=True,
    )
    call = renderer._render_candidate.call_args.kwargs
    assert call["final"] is False
    assert call["candidate"]["render_configuration"]["preview"] == render_config["final"]
    assert render_config["preview"]["width"] == 360


async def test_visual_ranking_uses_evidence_and_excludes_previous_scene(setup, monkeypatch) -> None:
    service, _config, repo = setup
    selector = SampleSelector(service.sample_settings)
    candidates = [
        {"startMs": start, "endMs": start + 1000, "transcriptExcerpt": ""}
        for start in (0, 500, 5000)
    ]
    selector._storyboard = AsyncMock(return_value="data:image/jpeg;base64,test")
    selector._rank = AsyncMock(
        return_value={"index": 0, "reason": "Visible chase", "title": "Chase"}
    )
    chosen = await selector.choose(
        candidates,
        source=repo.get_source.return_value,
        model="test",
        goal="most_action",
        excluded=candidates[0],
    )
    assert chosen["startMs"] == 5000
    assert selector._rank.call_args.kwargs["images"] == ["data:image/jpeg;base64,test"]
    assert chosen["sampleReason"] == "Visible chase"


async def test_rank_request_has_images_no_storage_and_checks_provider_choice(
    setup, monkeypatch
) -> None:
    service, _config, _repo = setup
    selector = SampleSelector(Settings(work_root=service.store.root, openai_api_key="test"))
    sent = []

    def respond(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content))
        return httpx.Response(
            200,
            json={
                "output": [
                    {
                        "content": [
                            {
                                "type": "output_text",
                                "text": json.dumps(
                                    {"index": 0, "reason": "Visible fight", "title": "Fight"}
                                ),
                            }
                        ]
                    }
                ]
            },
        )

    client_type = httpx.AsyncClient
    monkeypatch.setattr(
        "greenlight_workflow.sample_selection.httpx.AsyncClient",
        lambda **kwargs: client_type(transport=httpx.MockTransport(respond), **kwargs),
    )
    result = await selector._rank(
        [{"startMs": 0, "endMs": 1000}],
        model="vision-model",
        goal="most_action",
        images=["data:image/jpeg;base64,test"],
    )
    assert result["title"] == "Fight"
    assert sent[0]["store"] is False
    assert sent[0]["input"][1]["content"][1]["type"] == "input_image"
    await selector._rank(
        [{"startMs": 0, "endMs": 1000}],
        model="vision-model",
        goal="most_action",
        images=["data:image/jpeg;base64,test"],
    )
    assert len(sent) == 1
    with pytest.raises(ValueError, match="invalid"):
        selector._validate({"index": 99, "title": "bad", "reason": "bad"}, 1)


@pytest.mark.parametrize(
    "failure", [408, 409, 429, 500, 503, "timeout", "connection", 400, 401, 403]
)
async def test_ranking_provider_failure_recovery_survives_restart(
    setup, monkeypatch, failure
) -> None:
    service, config, repo = setup
    now = datetime(2026, 10, 11, tzinfo=UTC)
    monkeypatch.setattr("greenlight_workflow.samples.datetime", SimpleNamespace(now=lambda _: now))
    calls = []

    def respond(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        if len(calls) == 1:
            if failure == "timeout":
                raise httpx.ReadTimeout("Temporary timeout", request=req)
            if failure == "connection":
                raise httpx.ConnectError("Temporary connection failure", request=req)
            return httpx.Response(failure, headers={"retry-after": "37"})
        return httpx.Response(
            200,
            json={
                "output": [
                    {
                        "content": [
                            {
                                "type": "output_text",
                                "text": json.dumps(
                                    {"index": 0, "reason": "Visible fight", "title": "Fight"}
                                ),
                            }
                        ]
                    }
                ]
            },
        )

    client_type = httpx.AsyncClient
    monkeypatch.setattr(
        "greenlight_workflow.sample_selection.httpx.AsyncClient",
        lambda **kwargs: client_type(transport=httpx.MockTransport(respond), **kwargs),
    )
    selector = SampleSelector(Settings(work_root=service.store.root, openai_api_key="test"))
    decisions = []

    async def generate(_job, _fence):
        decisions.append(
            await selector._rank(
                [{"startMs": 0, "endMs": 15000}],
                model="vision-model",
                goal="most_action",
                images=["data:image/jpeg;base64,test"],
            )
        )

    await service.create(request(config, repo.get_source.return_value["id"]), config)
    job = service.next_job()
    service._generate = generate
    await service.run(job, 1, AsyncMock(return_value=False))
    persisted = service.read(UUID(job["id"]))
    assert not persisted["video_available"] and not decisions
    assert len(calls) == 1
    if failure in {400, 401, 403}:
        assert persisted["status"] == "failed"
        assert str(failure) in persisted["error"]
        assert "retry_count" not in persisted
        return

    delay = 5 if isinstance(failure, str) else 37
    assert persisted["status"] == "queued" and persisted["error"] is None
    assert persisted["retry_count"] == 1
    assert persisted["retry_at"] == now.timestamp() + delay
    restarted = SampleService(service.settings, repo)
    assert restarted.next_job() is None
    now += timedelta(seconds=delay)
    selector = SampleSelector(selector.settings)
    restarted._generate = generate
    await restarted.run(restarted.next_job(), 2, AsyncMock(return_value=False))
    assert restarted.read(UUID(job["id"]))["status"] == "completed"
    assert decisions[0]["title"] == "Fight" and len(calls) == 2
    await generate(job, 3)
    assert len(calls) == 2  # Successful ranking survives the restart and is reused.


async def test_sample_api_requires_token_and_returns_only_public_job(setup) -> None:
    service, config, repo = setup
    runtime = WorkflowRuntime(service.settings)
    runtime.samples, runtime.repository = service, repo
    app = create_app(
        Settings(workflow_executor_enabled=True, workflow_service_token="sample-token"), runtime
    )
    app.state.runtime = runtime  # No live executor or PostgreSQL in this API check.
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
    ) as client:
        body = {
            "sourceId": str(repo.get_source.return_value["id"]),
            "mode": "auto",
            "configuration": config,
        }
        assert (await client.post("/v1/samples", json=body)).status_code == 401
        headers = {"x-greenlight-token": "sample-token"}
        response = await client.post("/v1/samples", json=body, headers=headers)
        assert response.status_code == 202, response.text
        result = response.json()
        assert "configuration" not in result
        assert (await client.get(f"/v1/samples/{result['id']}", headers=headers)).json() == result
        assert (
            await client.delete(f"/v1/samples/{result['id']}", headers=headers)
        ).status_code == 409


@pytest.fixture
async def synthetic_media(setup):
    service, config, repo = setup
    ffmpeg = os.environ.get("TEST_FFMPEG_PATH") or shutil.which("ffmpeg")
    ffprobe = os.environ.get("TEST_FFPROBE_PATH") or shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("FFmpeg and ffprobe are required for synthetic media checks")
    source_root = service.settings.source_root
    source_root.mkdir()
    path = source_root / "fixture.mp4"
    await run_media_command(
        [
            ffmpeg,
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=12:duration=3",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=3",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            "-shortest",
            "-y",
            str(path),
        ]
    )
    source = repo.get_source.return_value
    source.update(
        content_hash=hashlib.sha256(path.read_bytes()).hexdigest(),
        file_size_bytes=path.stat().st_size,
    )
    service.settings = service.settings.model_copy(
        update={"ffmpeg_path": ffmpeg, "ffprobe_path": ffprobe}
    )
    service.sample_settings = service.sample_settings.model_copy(
        update={"ffmpeg_path": ffmpeg, "ffprobe_path": ffprobe}
    )
    from greenlight_workflow.ingestion import normalize_probe_metadata

    raw = await run_media_command(
        [ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)]
    )
    source["technical_metadata"] = normalize_probe_metadata(json.loads(raw.stdout))
    return service, config, repo, source, path, ffmpeg, ffprobe


async def test_visual_scan_and_storyboard_on_synthetic_media(synthetic_media) -> None:
    service, config, _repo, source, _path, _ffmpeg, _ffprobe = synthetic_media
    selector = SampleSelector(service.sample_settings)
    candidates = await selector.visual_candidates(source, config, [])
    assert candidates
    assert candidates[0]["startWordIndex"] == candidates[0]["endWordIndex"] == 0
    assert (await selector._storyboard(source, candidates[0])).startswith("data:image/jpeg;base64,")


async def test_visual_evidence_matches_source_timeline_with_delayed_streams(
    synthetic_media, monkeypatch
) -> None:
    import cv2
    import numpy as np

    from greenlight_workflow.ingestion import normalize_probe_metadata

    service, config, _repo, source, original, ffmpeg, ffprobe = synthetic_media
    path = original.with_name("delayed.mov")
    # Video is red at 2-6s and blue at 6-10s. The selected audio begins at 6s;
    # a second audio track at 0s keeps the normalized source origin at zero.
    await run_media_command(
        [
            ffmpeg,
            "-nostdin",
            "-v",
            "error",
            "-copyts",
            "-f",
            "lavfi",
            "-i",
            "color=red:s=320x180:r=12:d=4",
            "-f",
            "lavfi",
            "-i",
            "color=blue:s=320x180:r=12:d=4",
            "-f",
            "lavfi",
            "-i",
            "sine=duration=10",
            "-f",
            "lavfi",
            "-i",
            "sine=duration=4",
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0,setpts=PTS+2/TB[v];[3:a]asetpts=PTS+6/TB[a]",
            "-map",
            "[v]",
            "-map",
            "2:a",
            "-map",
            "[a]",
            "-c:v",
            "libx264",
            "-c:a",
            "pcm_s16le",
            "-fps_mode",
            "passthrough",
            "-y",
            str(path),
        ]
    )
    raw = await run_media_command(
        [ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)]
    )
    technical = normalize_probe_metadata(json.loads(raw.stdout))
    assert technical["timelineOriginMs"] == 0
    assert technical["video"]["startTimeMs"] == 2000
    assert technical["audio"][1]["startTimeMs"] == 6000
    source.update(
        original_path=path.name,
        content_hash=hashlib.sha256(path.read_bytes()).hexdigest(),
        technical_metadata=technical,
    )
    config["transcription"]["audioStreamIndex"] = 2
    selector = SampleSelector(service.sample_settings)
    proxy_frames = []

    async def observe_proxy(arguments, **kwargs):
        if "greenlight_workflow.sample_action_worker" in arguments:
            capture = cv2.VideoCapture(arguments[-1])
            try:
                while True:
                    ok, frame = capture.read()
                    if not ok:
                        break
                    proxy_frames.append(frame[45, 80].tolist())
            finally:
                capture.release()
        return await run_media_command(arguments, **kwargs)

    monkeypatch.setattr("greenlight_workflow.sample_selection.run_media_command", observe_proxy)
    candidates = await selector.visual_candidates(source, config, [])
    assert candidates and all(row["startMs"] >= 6000 for row in candidates)
    assert len(proxy_frames) == 8  # Four seconds at 2 fps, all from the blue interval.
    assert all(blue > 200 and red < 20 for blue, _green, red in proxy_frames)
    storyboard = await selector._storyboard(source, {"startMs": 6000, "endMs": 8000})
    pixels = cv2.imdecode(
        np.frombuffer(base64.b64decode(storyboard.split(",", 1)[1]), dtype=np.uint8),
        cv2.IMREAD_COLOR,
    )
    for y in (90, 272):
        for x in (160, 482, 804):
            blue, _green, red = pixels[y, x]
            assert blue > 200 and red < 20


async def test_existing_sample_renders_media_without_production_writes(synthetic_media) -> None:
    service, config, repo, source, path, ffmpeg, ffprobe = synthetic_media
    filters = await run_media_command([ffmpeg, "-hide_banner", "-filters"])
    if b" ass " not in filters.stdout:
        pytest.skip("FFmpeg needs libass; use TEST_FFMPEG_PATH to select a compatible build")
    transcript, checksum = service.production_store.write_content_addressed(
        service.production_store.root / "sources" / str(source["id"]),
        canonical_json({"words": [], "language": "en"}),
        ".json",
    )
    clip_id = uuid4()
    original = {
        "id": clip_id,
        "start_ms": 0,
        "end_ms": 2000,
        "start_word_index": 0,
        "end_word_index": 0,
        "transcript_excerpt": "",
        "publication_metadata": {"title": "Fixture"},
        "transcript_artifact_path": service.production_store.relative(transcript),
        "transcript_checksum": checksum,
        "configuration": config,
    }
    repo.get_sample_candidate.return_value = original
    before = copy.deepcopy(original)
    sample = await service.create(
        SampleRequest(
            source_id=source["id"], mode="existing", candidate_id=clip_id, configuration=config
        ),
        config,
    )
    job = service.read(UUID(sample["id"]))
    await service.run(job, 1, AsyncMock(return_value=False))
    assert job["status"] == "completed", job.get("error")
    output = await service.video(UUID(job["id"]))
    assert output.is_relative_to(service.store.root)
    assert original == before
    probed = await run_media_command(
        [ffprobe, "-v", "error", "-show_streams", "-of", "json", str(output)]
    )
    streams = json.loads(probed.stdout)["streams"]
    video = next(stream for stream in streams if stream["codec_type"] == "video")
    assert (video["width"], video["height"]) == (360, 640)
    service.delete(UUID(job["id"]))
    assert not output.exists()
    assert path.exists() and transcript.exists()


@pytest.mark.parametrize(
    "goal,dialogue,retry_endpoint",
    [
        ("most_action", False, False),
        ("best_overall", False, False),
        ("best_overall", True, False),
        ("best_overall", True, True),
    ],
)
async def test_auto_without_existing_clips_uses_visuals_and_renders_one(
    synthetic_media, monkeypatch, goal, dialogue, retry_endpoint
) -> None:
    service, config, repo, source, _path, _ffmpeg, _ffprobe = synthetic_media
    renders = []
    transcriptions = []

    async def transcribe(_service, audio, output, _configuration, **kwargs):
        words = (
            [
                {"index": index, "text": text, "startMs": index * 200, "endMs": index * 200 + 150}
                for index, text in enumerate(
                    (
                        "A surprising discovery changes everything about the world."
                        + (" For everyone." if retry_endpoint else "")
                    ).split()
                )
            ]
            if dialogue
            else []
        )
        transcriptions.append(True)
        payload = {"words": words, "language": "en"}
        content = canonical_json(payload)
        output.write_bytes(content)
        return {
            "wordCount": len(words),
            "language": "en",
            "durationMs": 3000,
            "timelineOffsetMs": kwargs["timeline_offset_ms"],
            "checksum": hashlib.sha256(content).hexdigest(),
        }

    async def render(renderer, **kwargs):
        renders.append(kwargs)
        path, checksum = renderer._store.write_content_addressed(
            renderer._store.root / "clips" / str(kwargs["candidate"]["id"]),
            b"synthetic-video",
            ".mp4",
        )
        await renderer._repository.persist_processing_artifact(
            artifact_type="preview_video",
            artifact_path=renderer._store.relative(path),
            checksum=checksum,
            clip_candidate_id=kwargs["candidate"]["id"],
            metadata={},
            configuration_hash="render-test",
        )

    monkeypatch.setattr(
        "greenlight_workflow.ingestion.IngestionService._create_transcript", transcribe
    )
    monkeypatch.setattr(RenderingService, "render_sample", render)
    from greenlight_workflow.clip_endings import EndpointDecision, EndpointReviewer
    from greenlight_workflow.selection import OpenAISelectionClient

    proposals = AsyncMock(
        return_value={
            "response": {},
            "structuredOutput": {
                "candidates": [
                    {
                        "startWordIndex": 0,
                        "endWordIndex": 8,
                        "selectionReason": "Complete surprising discovery",
                        "hook": "Surprising discovery",
                        "topicalTags": ["discovery"],
                    }
                ]
            },
        }
    )
    monkeypatch.setattr(OpenAISelectionClient, "select", proposals)
    endpoint_calls = []
    if retry_endpoint:
        candidates = proposals.return_value["structuredOutput"]["candidates"]
        candidates.append({**candidates[0], "endWordIndex": 9})

        def endpoint_response(request):
            context = json.loads(json.loads(request.content)["input"][1]["content"])
            endpoint_calls.append(context["proposedEndWordIndex"])
            if len(endpoint_calls) == 2:
                return httpx.Response(429, headers={"retry-after": "5"})
            end = context["proposedEndWordIndex"]
            last = context["words"][end - 1 - context["startWordIndex"]]["text"]
            decision = {
                "complete": True,
                "endWordIndex": end,
                "lastIncludedWord": "incorrect token" if len(endpoint_calls) == 3 else last,
                "reason": "Complete sentence",
            }
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "output": [
                        {"content": [{"type": "output_text", "text": json.dumps(decision)}]}
                    ],
                },
            )

        original_init = EndpointReviewer.__init__

        def endpoint_init(reviewer, _api_key, store):
            original_init(reviewer, "test", store, transport=httpx.MockTransport(endpoint_response))

        monkeypatch.setattr(EndpointReviewer, "__init__", endpoint_init)
    else:
        monkeypatch.setattr(
            EndpointReviewer,
            "review",
            AsyncMock(
                return_value=EndpointDecision(
                    end_word_index=8,
                    reason="Complete sentence",
                    path="endpoint.json",
                    checksum="a" * 64,
                    configuration_hash="b" * 64,
                )
            ),
        )
    ranking = AsyncMock(return_value={"index": 0, "reason": "Visible action", "title": "Action"})
    monkeypatch.setattr(SampleSelector, "_rank", ranking)
    sample = await service.create(request(config, source["id"], goal=goal), config)
    job = service.read(UUID(sample["id"]))
    await service.run(job, 1, AsyncMock(return_value=False))
    if retry_endpoint:
        assert job["status"] == "queued", job.get("error")
        assert not renders and not ranking.called
        job["retry_at"] = 0
        service.save(job)
        service = SampleService(service.settings, repo)
        job = service.next_job()
        await service.run(job, 2, AsyncMock(return_value=False))
        assert endpoint_calls == [8, 9, 9]  # The first validated ending survives the restart.
    assert job["status"] == "completed", job.get("error")
    assert len(renders) == 1
    if retry_endpoint:
        assert renders[0]["candidate"]["end_word_index"] == 8
    assert ranking.call_args.kwargs["images"][0].startswith("data:image/jpeg;base64,")
    repo.get_sample_candidate.assert_not_called()
    output = await service.video(UUID(sample["id"]))
    assert output.read_bytes() == b"synthetic-video"
    if dialogue:
        proposals.assert_awaited_once()
    else:
        proposals.assert_not_called()
    # Visual changes reuse the transcript and selected scene, but render a new sample.
    changed = copy.deepcopy(config)
    changed["rendering"]["colorFilter"] = "warm"
    again = await service.create(request(changed, source["id"], goal=goal), changed)
    again_job = service.read(UUID(again["id"]))
    await service.run(again_job, 2, AsyncMock(return_value=False))
    assert again_job["status"] == "completed", again_job.get("error")
    assert len(renders) == 2 and len(transcriptions) == 1
    assert ranking.await_count == 1
    assert (again_job["start_ms"], again_job["end_ms"]) == (job["start_ms"], job["end_ms"])
    service.delete(UUID(sample["id"]))
    service.delete(UUID(again["id"]))
    assert not output.exists()
