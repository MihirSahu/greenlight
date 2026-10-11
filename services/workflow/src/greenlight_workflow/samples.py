"""Isolated, durable sample queue consumed by the existing singleton executor."""

from __future__ import annotations

import asyncio
import json
import shutil
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4, uuid5

from pydantic import ConfigDict, model_validator

from .api_models import APIModel, ProcessingConfigurationResponse
from .artifact_store import ArtifactStore, configuration_hash
from .config import Settings
from .graph.state import WorkflowState
from .ingestion import IngestionService, sha256_file
from .rendering import RenderingService
from .repository import WorkflowRepository
from .sample_repository import SampleRepository, write_json
from .sample_selection import SAMPLE_SELECTION_VERSION, SampleSelector
from .selection import AnalysisRetryableError, AnalysisService, _render_config, selection_config
from .workflow_errors import WorkflowDeferredError

MAX_SAMPLE_RETRIES = 3


class SampleRequest(APIModel):
    model_config = ConfigDict(extra="forbid")
    source_id: UUID
    mode: Literal["existing", "auto"]
    candidate_id: UUID | None = None
    goal: Literal["best_overall", "most_action"] = "best_overall"
    quality: Literal["preview", "final"] = "preview"
    configuration: dict[str, Any]
    exclude_sample_id: UUID | None = None

    @model_validator(mode="after")
    def validate_mode(self) -> SampleRequest:
        if self.mode == "existing" and self.candidate_id is None:
            raise ValueError("Choose an existing clip")
        if self.mode == "auto" and self.candidate_id is not None:
            raise ValueError("Auto does not accept an existing clip ID")
        if self.mode == "existing" and self.exclude_sample_id is not None:
            raise ValueError("Pick another scene is available in Auto mode")
        ProcessingConfigurationResponse.model_validate(self.configuration)
        return self


class SampleClipResponse(APIModel):
    id: UUID
    start_ms: int
    end_ms: int
    title: str
    transcript_excerpt: str


class SampleResponse(APIModel):
    id: UUID
    source_id: UUID
    mode: Literal["existing", "auto"]
    goal: Literal["best_overall", "most_action"]
    quality: Literal["preview", "final"]
    status: Literal["queued", "running", "completed", "failed"]
    stage: str
    created_at: str
    error: str | None = None
    title: str | None = None
    reason: str | None = None
    start_ms: int | None = None
    end_ms: int | None = None
    video_available: bool = False


def selection_cache_key(source: Mapping[str, Any], configuration: Mapping[str, Any]) -> str:
    return configuration_hash(
        {
            "version": SAMPLE_SELECTION_VERSION,
            "source": source["content_hash"],
            "transcription": configuration["transcription"],
            "selection": configuration["selection"],
            "trailingFootageMs": configuration["rendering"]["trailingFootageMs"],
            "sceneThreshold": configuration["rendering"]["sceneThreshold"],
            "sceneFlipProbability": configuration["rendering"]["sceneFlipProbability"],
        }
    )


class SampleService:
    def __init__(self, settings: Settings, repository: WorkflowRepository) -> None:
        self.settings = settings
        self.repository = repository
        self.production_store = ArtifactStore(settings.work_root)
        self.store = ArtifactStore(self.production_store.root / "samples")
        self.sample_settings = settings.model_copy(update={"work_root": self.store.root})

    def read(self, sample_id: UUID) -> dict[str, Any]:
        path = self.store.resolve(f"jobs/{sample_id}.json")
        return dict(json.loads(path.read_bytes()))

    def save(self, job: Mapping[str, Any]) -> None:
        write_json(self.store, self.store.root / "jobs" / f"{UUID(str(job['id']))}.json", job)

    def public(self, job: Mapping[str, Any]) -> dict[str, Any]:
        return SampleResponse.model_validate(job).model_dump(by_alias=True, mode="json")

    def list_jobs(self) -> list[dict[str, Any]]:
        root = self.store.root / "jobs"
        if not root.exists():
            return []
        jobs = []
        for path in root.glob("*.json"):
            try:
                jobs.append(self.read(UUID(path.stem)))
            except (ValueError, OSError, RuntimeError):
                continue
        return sorted(jobs, key=lambda row: row["created_at"], reverse=True)

    async def create(self, request: SampleRequest, effective: dict[str, Any]) -> dict[str, Any]:
        source = await self.repository.get_source(request.source_id)
        if (
            request.candidate_id
            and await self.repository.get_sample_candidate(request.source_id, request.candidate_id)
            is None
        ):
            raise ValueError("The selected clip does not belong to this source")
        excluded_interval = None
        if request.exclude_sample_id:
            previous = self.read(request.exclude_sample_id)
            if previous["source_id"] != str(request.source_id) or previous["status"] != "completed":
                raise ValueError("Pick another scene requires a completed sample from this source")
            excluded_interval = {"startMs": previous["start_ms"], "endMs": previous["end_ms"]}
        selection_config(effective, self.settings)
        # Validate transcription options before committing a queue item.
        IngestionService(self.sample_settings, self.repository)._transcription_config(effective)
        _render_config(effective, self.settings)
        job = {
            **request.model_dump(mode="json", by_alias=False),
            "configuration": effective,
            "id": str(uuid4()),
            "source_hash": str(source["content_hash"]),
            "created_at": datetime.now(UTC).isoformat(),
            "status": "queued",
            "stage": "Waiting for the processing worker",
            "error": None,
            "video_available": False,
            "excluded_interval": excluded_interval,
        }
        self.save(job)
        return self.public(job)

    def next_job(self) -> dict[str, Any] | None:
        now = datetime.now(UTC).timestamp()
        return next(
            (
                job
                for job in reversed(self.list_jobs())
                if job["status"] in {"queued", "running"} and job.get("retry_at", 0) <= now
            ),
            None,
        )

    async def run(
        self,
        job: dict[str, Any],
        execution_fence: int,
        paused: Callable[[], Awaitable[bool]],
    ) -> None:
        job.update(status="running", error=None)
        job.pop("retry_at", None)
        self.save(job)
        task = asyncio.create_task(self._generate(job, execution_fence))
        monitor = asyncio.create_task(self._wait_for_pause(paused))
        try:
            done, _ = await asyncio.wait({task, monitor}, return_when=asyncio.FIRST_COMPLETED)
            if monitor in done:
                await monitor  # A failed pause check also cancels processing.
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                job.update(status="queued", stage="Paused; waiting for processing to resume")
            else:
                await task
                job.update(status="completed", stage="Sample ready", video_available=True)
        except asyncio.CancelledError:
            job.update(status="queued", stage="Interrupted; waiting for the processing worker")
            raise
        except (WorkflowDeferredError, AnalysisRetryableError) as error:
            retries = job.get("retry_count", 0)
            if retries < MAX_SAMPLE_RETRIES:
                retries += 1
                delay = max(error.retry_after_seconds, 5 * 2 ** (retries - 1))
                job.update(
                    status="queued",
                    retry_count=retries,
                    retry_at=datetime.now(UTC).timestamp() + delay,
                    stage=(
                        f"Temporary processing error: {error}. "
                        f"Automatic retry {retries}/{MAX_SAMPLE_RETRIES} in {delay}s "
                        "using cached work"
                    ),
                )
            else:
                job.update(
                    status="failed",
                    stage="Sample generation failed",
                    error=f"{error} (after {MAX_SAMPLE_RETRIES} automatic retries)",
                )
        except Exception as error:
            job.update(status="failed", stage="Sample generation failed", error=str(error))
        finally:
            task.cancel()
            monitor.cancel()
            await asyncio.gather(task, monitor, return_exceptions=True)
            self.save(job)

    @staticmethod
    async def _wait_for_pause(paused: Callable[[], Awaitable[bool]]) -> None:
        interval = asyncio.Event()
        while True:
            if await paused():
                return
            try:
                await asyncio.wait_for(interval.wait(), timeout=0.5)
            except TimeoutError:
                pass

    async def _generate(self, job: dict[str, Any], fence: int) -> None:
        source_id, run_id = UUID(job["source_id"]), UUID(job["id"])
        source = await self.repository.get_source(source_id)
        if source["content_hash"] != job["source_hash"]:
            raise ValueError("The registered source changed; create a new sample")
        config = job["configuration"]
        adapter = SampleRepository(
            self.repository,
            self.production_store,
            self.store,
            source,
            config,
            selection_cache_key(source, config),
        )
        ingestion = IngestionService(self.sample_settings, adapter.processing_repository())
        state: WorkflowState = {"workflow_run_id": str(run_id), "source_id": str(source_id)}

        def stage(value: str) -> None:
            job["stage"] = value
            self.save(job)

        stage("Checking the source")
        state.update(await ingestion.probe(state, fence))
        if job["mode"] == "existing":
            existing = await self.repository.get_sample_candidate(
                source_id, UUID(job["candidate_id"])
            )
            if existing is None:
                raise ValueError("The selected clip is no longer available")
            # Existing mode preserves the chosen dialogue, audio track, and boundaries.
            # Only rendering overrides apply; upstream options are disabled in the UI.
            adapter.configuration = {
                **config,
                "transcription": existing["configuration"].get("transcription", {}),
            }
            candidate = {
                **existing,
                **adapter.source,
                "id": uuid5(run_id, "sample-candidate"),
                "configuration": adapter.configuration,
                "render_configuration": _render_config(config, self.sample_settings),
            }
            candidate["transcript_artifact_path"] = await adapter.import_transcript(
                existing["transcript_artifact_path"], existing["transcript_checksum"]
            )
            job.update(
                title=existing.get("publication_metadata", {}).get("title") or "Existing clip",
                reason="Re-rendered the selected clip with temporary rendering settings.",
            )
        else:
            stage("Transcribing the source (reusing compatible cached transcripts)")
            state.update(await ingestion.transcribe(state, fence))
            transcript_row = adapter.catalog["transcript"]
            transcript = json.loads(
                self.store.resolve(transcript_row["artifact_path"]).read_bytes()
            )
            words = transcript["words"]
            selector = SampleSelector(self.sample_settings)
            chosen = adapter.catalog.get("selected", {}).get(job["goal"])
            if chosen and chosen.get("transcriptChecksum") != transcript_row["checksum"]:
                chosen = None
            excluded = job.get("excluded_interval")
            if excluded:
                chosen = None
            if chosen is None:
                candidates = (
                    adapter.catalog.get("candidates", [])
                    if adapter.catalog.get("candidate_transcript_checksum")
                    == transcript_row["checksum"]
                    else []
                )
                if job["goal"] == "best_overall" and not candidates and words:
                    stage("Finding promising scenes throughout the source")
                    analysis = AnalysisService(
                        self.sample_settings,
                        adapter.processing_repository(),
                        reject_invalid_endpoints=True,
                    )
                    try:
                        state.update(await analysis.prepare_chunks(state, fence))
                        state["transcript_chunk_cursor"] = 0
                        while state["transcript_chunk_cursor"] < state["transcript_chunk_count"]:
                            stage(
                                f"Analyzing transcript {state['transcript_chunk_cursor'] + 1}"
                                f" / {state['transcript_chunk_count']}"
                            )
                            state.update(await analysis.analyze_chunk(state, fence))
                        stage("Checking scene endings")
                        state.update(await analysis.finalize_candidates(state, fence))
                        candidates = adapter.candidates
                    finally:
                        await analysis.aclose()
                if job["goal"] == "most_action" or not candidates:
                    stage("Scanning the full source for visual action")
                    candidates = await selector.visual_candidates(adapter.source, config, words)
                stage("Comparing scenes using dialogue and visual storyboards")
                chosen = await selector.choose(
                    candidates,
                    source=adapter.source,
                    model=config["selection"]["model"],
                    goal=job["goal"],
                    excluded=excluded,
                )
                chosen["transcriptChecksum"] = transcript_row["checksum"]
                adapter.catalog.setdefault("selected", {})[job["goal"]] = chosen
                adapter.save()
            stage("Preparing the selected scene")
            candidate = {
                **adapter.source,
                "id": uuid5(run_id, "sample-candidate"),
                "configuration": config,
                "start_ms": chosen["startMs"],
                "end_ms": chosen["endMs"],
                "start_word_index": chosen["startWordIndex"],
                "end_word_index": chosen["endWordIndex"],
                "transcript_excerpt": chosen["transcriptExcerpt"],
                "transcript_artifact_path": transcript_row["artifact_path"],
                "transcript_checksum": transcript_row["checksum"],
                "publication_metadata": {"title": chosen["sampleTitle"]},
                "render_configuration": _render_config(config, self.sample_settings),
            }
            job.update(title=chosen["sampleTitle"], reason=chosen["sampleReason"])
        job.update(
            start_ms=candidate["start_ms"],
            end_ms=candidate["end_ms"],
            sample_candidate_id=str(candidate["id"]),
        )
        stage("Rendering one sample clip")
        renderer = RenderingService(self.sample_settings, adapter.processing_repository())
        await renderer.render_sample(
            run_id=run_id,
            source_id=source_id,
            execution_fence=fence,
            candidate=candidate,
            final_quality=job["quality"] == "final",
        )
        artifact = next(
            row
            for row in reversed(adapter.catalog["artifacts"])
            if row["artifact_type"] == "preview_video"
            and str(row.get("clip_candidate_id")) == str(candidate["id"])
        )
        job.update(video_path=artifact["path"], video_checksum=artifact["checksum"])

    async def video(self, sample_id: UUID) -> Path:
        job = self.read(sample_id)
        if job["status"] != "completed":
            raise ValueError("The sample video is not ready")
        path = self.store.resolve(job["video_path"])
        if await sha256_file(path) != job["video_checksum"]:
            raise ValueError("The sample video checksum does not match")
        return path

    def delete(self, sample_id: UUID) -> None:
        job = self.read(sample_id)
        if job["status"] in {"queued", "running"}:
            raise ValueError("Wait for sample generation to finish before deleting it")
        candidate_id = job.get("sample_candidate_id")
        if candidate_id:
            directory = self.store.root / "clips" / str(UUID(candidate_id))
            if directory.exists():
                resolved = directory.resolve(strict=True)
                if not resolved.is_relative_to(self.store.root) or directory.is_symlink():
                    raise ValueError("The sample directory is invalid")
                shutil.rmtree(directory)
        self.store.resolve(f"jobs/{sample_id}.json").unlink()
