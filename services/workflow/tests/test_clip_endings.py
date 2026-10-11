from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from anyio import Path as AsyncPath

from greenlight_workflow import clip_endings, selection
from greenlight_workflow.artifact_store import ArtifactStore, canonical_json, sha256_bytes
from greenlight_workflow.clip_endings import (
    EndpointReviewer,
    endpoint_context,
    trailing_end_ms,
    validate_endpoint,
)
from greenlight_workflow.config import Settings
from greenlight_workflow.rendering import build_ass_captions
from greenlight_workflow.selection import (
    AnalysisService,
    _config_from_manifest,
    _render_config,
    selection_config,
)
from greenlight_workflow.workflow_errors import WorkflowDeferredError


def dialogue() -> list[dict[str, Any]]:
    text = (
        "You will stay and run the new demo When the reviewer believes you're ready you will "
        "join us "
        "Boss Boss Oh this is an enormous responsibility Director Perhaps a colleague with more "
        "experience Number one in their class extensive knowledge of presenting techniques an "
        "impressive "
        "engineering background I believe Sam Rivera will do an excellent job Oh"
    ).split()
    result = [
        dict(index=i, text=word, startMs=i * 400, endMs=i * 400 + 300)
        for i, word in enumerate(text)
    ]
    result[-3]["endMs"] = result[-3]["startMs"]  # Real Whisper zero-duration "excellent".
    return result


def answer(end: int | None, last: str | None = "job") -> dict[str, Any]:
    return dict(
        complete=end is not None,
        endWordIndex=end,
        lastIncludedWord=last if end is not None else None,
        reason="Complete the thought",
    )


def response(value: object) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "status": "completed",
            "output": [{"content": [{"type": "output_text", "text": json.dumps(value)}]}],
        },
    )


def test_context_crosses_chunks_and_honors_word_time_and_duration_limits() -> None:
    words = dialogue()
    end = len(words) - 2  # "excellent" is the chunk's last word, but not the transcript's.
    context = endpoint_context(words, 0, end, latest_end_ms=60_000)
    assert context["words"][-2]["text"] == "job"
    assert validate_endpoint(answer(end + 1), context)["endWordIndex"] == end + 1
    with pytest.raises(ValueError, match="last included word"):
        validate_endpoint(answer(end), context)
    with pytest.raises(ValueError):
        validate_endpoint(answer(True), context)
    long_words = [dict(text="word", startMs=i * 100, endMs=i * 100 + 50) for i in range(100)]
    assert len(endpoint_context(long_words, 0, 1, latest_end_ms=60_000)["words"]) == 41
    long_words = [dict(text="word", startMs=i * 1000, endMs=i * 1000 + 500) for i in range(100)]
    assert len(endpoint_context(long_words, 0, 1, latest_end_ms=60_000)["words"]) == 11
    assert (
        len(endpoint_context(words, 0, end, latest_end_ms=words[end - 1]["endMs"])["words"]) == end
    )
    assert validate_endpoint(answer(None), context)["complete"] is False


@pytest.mark.parametrize("change", ["none", "transcript", "bounds", "model", "prompt"])
async def test_validated_cache_reuse_and_identity(tmp_path: Path, monkeypatch, change: str) -> None:
    words = dialogue()
    end = len(words) - 1
    context = endpoint_context(words, 0, end - 1, latest_end_ms=60_000)
    calls = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        return response(answer(end))

    store = ArtifactStore(tmp_path)
    transport = httpx.MockTransport(respond)
    first = await EndpointReviewer("test", store, transport=transport).review(
        model="selection-model", transcript_checksum="a", context=context
    )
    if change == "prompt":
        monkeypatch.setattr(clip_endings, "ENDPOINT_PROMPT_VERSION", "next-prompt")
    if change == "bounds":
        context = endpoint_context(words, 1, end - 1, latest_end_ms=60_000)
    second = await EndpointReviewer("test", store, transport=transport).review(
        model="other-model" if change == "model" else "selection-model",
        transcript_checksum="b" if change == "transcript" else "a",
        context=context,
    )
    assert len(calls) == (1 if change == "none" else 2)
    assert (first.path == second.path) == (change == "none")
    assert calls[0]["text"]["format"]["strict"] is True
    assert calls[0]["model"] == "selection-model"


@pytest.mark.parametrize("failure", ["wrong_index", "incomplete", "rate_limit", "refusal"])
async def test_provider_failures_defer_without_caching(tmp_path: Path, failure: str) -> None:
    words = dialogue()
    context = endpoint_context(words, 0, len(words) - 2, latest_end_ms=60_000)
    bad = {
        "wrong_index": response(answer(len(words) - 2)),
        "incomplete": httpx.Response(200, json={"status": "incomplete"}),
        "rate_limit": httpx.Response(429, headers={"retry-after": "30"}),
        "refusal": httpx.Response(200, json={"status": "completed", "output": []}),
    }[failure]
    reviewer = EndpointReviewer(
        "test", ArtifactStore(tmp_path), transport=httpx.MockTransport(lambda _: bad)
    )
    with pytest.raises(WorkflowDeferredError) as error:
        await reviewer.review(model="configured-model", transcript_checksum="a", context=context)
    if failure == "rate_limit":
        assert error.value.retry_after_seconds == 30
    assert [path async for path in AsyncPath(tmp_path).rglob("*.json")] == []


@pytest.mark.parametrize(
    ("next_word", "cuts", "media_end", "maximum", "expected"),
    [
        (None, (), 50_000, 50_000, 11_500),  # Silence: the requested breathing room.
        (10_000, (), 50_000, 50_000, 10_000),  # Immediate next dialogue.
        (9_900, (), 50_000, 50_000, 10_000),  # Overlapping word timestamps.
        (11_000, (), 50_000, 50_000, 11_000),
        (None, (9_950, 10_600, 11_100), 50_000, 50_000, 10_600),
        (None, (10_000,), 50_000, 50_000, 10_000),
        (None, (), 10_400, 50_000, 10_400),
        (None, (), 50_000, 10_700, 10_700),
    ],
)
def test_trailing_footage_caps(next_word, cuts, media_end, maximum, expected) -> None:
    assert (
        trailing_end_ms(
            10_000,
            requested_ms=1_500,
            next_word_start_ms=next_word,
            scene_cuts_ms=cuts,
            media_end_ms=media_end,
            maximum_end_ms=maximum,
        )
        == expected
    )
    assert (
        trailing_end_ms(
            10_000,
            requested_ms=0,
            next_word_start_ms=None,
            media_end_ms=50_000,
            maximum_end_ms=50_000,
        )
        == 10_000
    )


@pytest.mark.parametrize(
    "completion",
    [
        "complete",
        "unavailable",
        "duration_limit",
        "invalid_sample",
        "invalid_production",
        "rate_limit",
    ],
)
async def test_corrected_dialogue_and_video_interval_before_persistence(
    tmp_path, monkeypatch, completion
) -> None:
    words = dialogue()
    raw_end = len(words) - 2
    speech_end = words[raw_end]["endMs"]
    source_root = tmp_path / "sources"
    source_root.mkdir()
    (source_root / "source.mp4").write_bytes(b"source")
    settings = Settings(_env_file=None, source_root=source_root, work_root=tmp_path / "work")
    cfg = {
        "clipPolicyVersion": 2,
        "selection": {"minDurationMs": 1000, "maxDurationMs": 60_000, "boundaryWindowWords": 0},
        "rendering": {"framingMode": "fit_blur", "trailingFootageMs": 1500},
    }
    if completion == "duration_limit":
        cfg["selection"]["maxDurationMs"] = words[raw_end - 1]["endMs"]
    inputs = {
        "configuration": cfg,
        "checksum": "transcript-hash",
        "original_path": "source.mp4",
        "content_hash": sha256_bytes(b"source"),
        "file_size_bytes": 6,
        "technical_metadata": {
            "primaryVideoStreamIndex": 0,
            "primaryAudioStreamIndex": 1,
            "audio": [{"index": 1, "timelineOffsetMs": 0}],
            "streams": [{"index": 0, "durationMs": 60_000}, {"index": 1, "durationMs": 60_000}],
        },
    }
    repository = AsyncMock()
    service = AnalysisService(
        settings,
        repository,
        client=cast(Any, object()),
        reject_invalid_endpoints=completion in {"invalid_sample", "rate_limit"},
    )
    contexts = []

    def respond(request):
        context = json.loads(json.loads(request.content)["input"][1]["content"])
        contexts.append(context)
        if completion == "rate_limit":
            return httpx.Response(429, headers={"retry-after": "30"})
        if completion.startswith("invalid_"):
            return response(answer(raw_end))  # The last word does not match the index.
        if completion != "complete":
            return response(answer(None))
        return response(answer(raw_end + 1))

    service._endpoint_reviewer = EndpointReviewer(
        "test", service._store, transport=httpx.MockTransport(respond)
    )
    cuts = AsyncMock(return_value=[])
    monkeypatch.setattr(selection, "detect_scenes", cuts)
    proposals = [
        dict(
            startWordIndex=0,
            endWordIndex=raw_end,
            chunkStartWordIndex=0,
            chunkEndWordIndex=raw_end,
            selectionReason="Complete scene",
            hook="A new presenter",
            topicalTags=[],
        )
    ]
    config = selection_config(cfg, settings)
    store = service._store
    transcript_path, inputs["checksum"] = store.write_content_addressed(
        store.root, canonical_json({"words": words}), ".json"
    )
    inputs["artifact_path"] = store.relative(transcript_path)
    manifest_path, manifest_checksum = store.write_content_addressed(
        store.root,
        canonical_json(
            {
                "schemaVersion": 1,
                "configuration": config.as_dict(),
                "chunks": [],
                "transcriptChecksum": inputs["checksum"],
            }
        ),
        ".chunks.json",
    )
    response_path, response_checksum = store.write_content_addressed(
        store.root,
        canonical_json(
            {
                "schemaVersion": 1,
                "chunkOrdinal": 0,
                "chunk": {"startWordIndex": 0, "endWordIndex": raw_end},
                "structuredOutput": {"candidates": proposals * 2},
            }
        ),
        ".selection.json",
    )
    repository.get_analysis_inputs.return_value = inputs
    repository.list_processing_artifacts.return_value = [
        {"path": store.relative(response_path), "checksum": response_checksum}
    ]
    state = dict(
        workflow_run_id=str(uuid4()),
        source_id=str(uuid4()),
        transcript_id=str(uuid4()),
        transcript_chunk_manifest_path=store.relative(manifest_path),
        transcript_chunk_manifest_checksum=manifest_checksum,
        analysis_configuration_hash="test-config",
        transcript_chunk_count=1,
    )
    if completion in {"invalid_production", "rate_limit"}:
        with pytest.raises(WorkflowDeferredError):
            await service.finalize_candidates(cast(Any, state), 1)
        repository.persist_candidates.assert_not_called()
        return
    await service.finalize_candidates(cast(Any, state), 1)
    candidates = repository.persist_candidates.call_args.kwargs["candidates"]
    manifests = [
        call.kwargs
        for call in repository.persist_processing_artifact.call_args_list
        if call.kwargs["artifact_type"] == "candidate_manifest"
    ]
    saved = json.loads(store.resolve(manifests[0]["artifact_path"]).read_text())
    decisions = saved["validationDecisions"]
    assert len(contexts) == (2 if completion == "invalid_sample" else 1)
    assert saved["candidates"] == [
        {
            **item,
            "provenance": {
                key: value
                for key, value in item["provenance"].items()
                if key != "candidateManifestArtifactPath"
            },
        }
        for item in candidates
    ]
    if completion != "complete":
        assert candidates == []
        assert decisions[0]["reason"] == "incomplete_ending"
        if completion == "duration_limit":
            assert contexts[0]["words"][-1]["text"] == "excellent"
        return
    candidate = candidates[0]
    assert candidate["endWordIndex"] == raw_end + 1
    assert candidate["transcriptExcerpt"].endswith("excellent job")
    assert candidate["endMs"] >= speech_end
    assert candidate["endMs"] == words[-1]["startMs"]  # Next unselected "Oh" caps tail.
    assert candidate["boundaryMetadata"]["trailingFootageMs"] == 100
    captions = build_ass_captions(
        words[candidate["startWordIndex"] : candidate["endWordIndex"]],
        clip_start_ms=candidate["startMs"],
    )
    assert "excellent job" in captions
    assert " job Oh" not in captions
    assert any(
        call.kwargs["artifact_type"] == "endpoint_review"
        for call in repository.persist_processing_artifact.call_args_list
    )
    assert len(candidates) == 1
    assert decisions[1]["reason"] == "near_duplicate"
    assert (
        repository.persist_candidates.call_args.kwargs["render_configuration"]["clipPolicyVersion"]
        == 2
    )


def test_legacy_and_new_policy_manifest_round_trip() -> None:
    settings = Settings(_env_file=None)
    legacy = selection_config({}, settings)
    new = selection_config({"clipPolicyVersion": 2}, settings)
    assert legacy.as_dict()["processorContractVersion"] == 2
    assert "clipPolicyVersion" not in legacy.as_dict()
    assert "trailingFootageMs" not in legacy.as_dict()
    assert new.as_dict()["processorContractVersion"] == 3
    assert new.trailing_footage_ms == 1500
    assert _config_from_manifest({"configuration": legacy.as_dict()}) == legacy
    assert _config_from_manifest({"configuration": new.as_dict()}) == new
    assert _render_config({}, settings)["framingMode"] == "center_crop"
    assert "clipPolicyVersion" not in _render_config({}, settings)
    assert _render_config({"clipPolicyVersion": 2}, settings)["clipPolicyVersion"] == 2
    assert _render_config({"clipPolicyVersion": 2}, settings)["framingMode"] == "fit_blur"
    assert "mediaPolicyVersion" not in _render_config({"clipPolicyVersion": 2}, settings)
    media = _render_config(
        {
            "clipPolicyVersion": 2,
            "mediaPolicyVersion": 2,
            "selection": {"model": "configured-subtitle-model"},
        },
        settings,
    )
    assert media["subtitleLanguage"] == "en"
    assert media["subtitleModel"] == "configured-subtitle-model"
    assert media["audioChannels"] == 2 and media["audioSampleRate"] == 48_000
    center = {"clipPolicyVersion": 2, "rendering": {"framingMode": "center_crop"}}
    assert "centerCropScale" not in _render_config(center, settings)
    assert (
        _render_config({**center, "framingPolicyVersion": 2}, settings)["centerCropScale"] == 0.75
    )
    full_frame = {"framingPolicyVersion": 2, "rendering": {"framingMode": "fit_blur"}}
    assert "centerCropScale" not in _render_config(full_frame, settings)
    for scale in [0.5, 0.63, 0.75, 1]:
        custom = {"rendering": {"framingMode": "center_crop", "centerCropScale": scale}}
        assert (
            _render_config({**custom, "framingPolicyVersion": 3}, settings)["centerCropScale"]
            == scale
        )
        assert (
            _render_config({**custom, "framingPolicyVersion": 2}, settings)["centerCropScale"]
            == 0.75
        )
        assert "centerCropScale" not in _render_config(custom, settings)

    assert (
        _render_config(
            {"clipPolicyVersion": 2, "rendering": {"framingMode": "center_crop"}}, settings
        )["framingMode"]
        == "center_crop"
    )


@pytest.mark.parametrize(
    "provider, model", [("openai", "whisper-1"), ("faster-whisper", "large-v3")]
)
def test_new_policy_keeps_compatible_transcription_cache(tmp_path, provider, model) -> None:
    from greenlight_workflow.ingestion import IngestionService, transcript_configuration_hash

    service = IngestionService(
        Settings(_env_file=None, source_root=tmp_path / "s", work_root=tmp_path / "w"),
        cast(Any, None),
    )
    original = {
        "transcription": {"provider": provider, "model": model},
        "rendering": {"framingMode": "center_crop"},
    }
    updated = {
        **original,
        "clipPolicyVersion": 2,
        "rendering": {"framingMode": "fit_blur", "trailingFootageMs": 1500},
    }
    assert transcript_configuration_hash(service._transcription_config(original), "audio") == (
        transcript_configuration_hash(service._transcription_config(updated), "audio")
    )
