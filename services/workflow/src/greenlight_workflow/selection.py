from __future__ import annotations

import asyncio
import importlib.metadata
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

import httpx

from .artifact_store import (
    ArtifactPathError,
    ArtifactStore,
    canonical_json,
    configuration_hash,
    sha256_bytes,
)
from .clip_endings import (
    ENDPOINT_PROMPT_VERSION,
    EndpointDecisionInvalidError,
    EndpointReviewer,
    endpoint_context,
    trailing_end_ms,
)
from .config import Settings
from .graph.state import WorkflowState
from .http_retry import retry_after_seconds
from .ingestion import SourceValidationError, select_analysis_audio_stream, sha256_file
from .media_timeline import (
    MediaTimelineError,
    primary_video_timeline_range_ms,
    stream_timeline_range_ms,
)
from .repository import WorkflowRepository
from .scene_detection import detect_scenes
from .scene_effects import source_scene_map, validate_effect_settings, validate_visual_settings
from .workflow_errors import WorkflowUserActionRequiredError

CHUNK_MANIFEST_SCHEMA_VERSION = 1
SELECTION_RESPONSE_SCHEMA_VERSION = 1
SELECTION_PROCESSOR_CONTRACT_VERSION = 3
LEGACY_SELECTION_PROCESSOR_CONTRACT_VERSION = 2


class AnalysisRetryableError(RuntimeError):
    def __init__(
        self,
        message: str,
        retry_after_seconds: int = 5,
        *,
        honor_retry_after: bool = False,
    ) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds
        self.honor_retry_after = honor_retry_after


class SelectionClient(Protocol):
    async def select(
        self,
        *,
        model: str,
        prompt_revision: str,
        chunk: Mapping[str, Any],
    ) -> Mapping[str, Any]: ...


class OpenAISelectionClient:
    """Minimal Responses API client using strict JSON-schema output."""

    def __init__(self, api_key: str, *, timeout_seconds: float = 120) -> None:
        self._api_key = api_key
        self._client = httpx.AsyncClient(timeout=timeout_seconds)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def select(
        self,
        *,
        model: str,
        prompt_revision: str,
        chunk: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        if not self._api_key:
            raise WorkflowUserActionRequiredError(
                "OPENAI_API_KEY is required for transcript analysis"
            )
        payload = _responses_request(model, prompt_revision, chunk)
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                response = await self._client.post(
                    "https://api.openai.com/v1/responses",
                    headers={
                        "authorization": f"Bearer {self._api_key}",
                        "content-type": "application/json",
                    },
                    json=payload,
                )
                if response.status_code in {401, 403}:
                    raise WorkflowUserActionRequiredError(
                        "OpenAI rejected the configured API credential"
                    )
                if response.status_code in {408, 409, 429} or response.status_code >= 500:
                    retry_after = retry_after_seconds(response.headers)
                    raise AnalysisRetryableError(
                        f"OpenAI Responses API returned {response.status_code}",
                        retry_after or 5,
                        honor_retry_after=retry_after is not None,
                    )
                if 400 <= response.status_code < 500:
                    raise SourceValidationError(
                        "OpenAI permanently rejected the transcript-analysis request "
                        f"with status {response.status_code}"
                    )
                response.raise_for_status()
                body = response.json()
                output_text = _response_output_text(body)
                parsed = json.loads(output_text)
                _validate_selection_output(parsed)
                return {"response": body, "structuredOutput": parsed}
            except WorkflowUserActionRequiredError:
                raise
            except (httpx.HTTPError, json.JSONDecodeError, AnalysisRetryableError) as error:
                last_error = error
                if attempt < 2:
                    if isinstance(error, AnalysisRetryableError) and error.honor_retry_after:
                        if error.retry_after_seconds > 5:
                            break
                        delay = error.retry_after_seconds
                    else:
                        delay = 0.5 * (2**attempt)
                    await asyncio.sleep(delay)
        retry_after = (
            last_error.retry_after_seconds if isinstance(last_error, AnalysisRetryableError) else 5
        )
        raise AnalysisRetryableError(
            f"Transcript analysis failed: {last_error}",
            retry_after,
        )


@dataclass(frozen=True)
class SelectionConfig:
    provider: str
    model: str
    prompt_revision: str
    chunk_size_words: int
    chunk_overlap_words: int
    min_duration_ms: int
    max_duration_ms: int
    silence_gap_ms: int
    boundary_window_words: int
    overlap_threshold: float
    warning_threshold: int
    hard_ceiling: int
    clip_policy_version: int = 1
    trailing_footage_ms: int = 0
    scene_threshold: float = 0.3

    def as_dict(self) -> dict[str, object]:
        result: dict[str, object] = {
            "provider": self.provider,
            "model": self.model,
            "promptRevision": self.prompt_revision,
            "chunkSizeWords": self.chunk_size_words,
            "chunkOverlapWords": self.chunk_overlap_words,
            "minDurationMs": self.min_duration_ms,
            "maxDurationMs": self.max_duration_ms,
            "silenceGapMs": self.silence_gap_ms,
            "boundaryWindowWords": self.boundary_window_words,
            "overlapThreshold": self.overlap_threshold,
            "warningThreshold": self.warning_threshold,
            "hardCeiling": self.hard_ceiling,
            "processorContractVersion": LEGACY_SELECTION_PROCESSOR_CONTRACT_VERSION,
        }
        if self.clip_policy_version == 2:
            result.update(
                processorContractVersion=SELECTION_PROCESSOR_CONTRACT_VERSION,
                clipPolicyVersion=2,
                endpointPromptRevision=ENDPOINT_PROMPT_VERSION,
                trailingFootageMs=self.trailing_footage_ms,
                sceneThreshold=self.scene_threshold,
            )
        return result


class AnalysisService:
    def __init__(
        self,
        settings: Settings,
        repository: WorkflowRepository,
        client: SelectionClient | None = None,
        *,
        reject_invalid_endpoints: bool = False,
    ) -> None:
        self._settings = settings
        self._repository = repository
        self._reject_invalid_endpoints = reject_invalid_endpoints
        self._store = ArtifactStore(settings.work_root)
        self._endpoint_reviewer = EndpointReviewer(
            settings.openai_api_key.get_secret_value(), self._store
        )
        self._owned_client: OpenAISelectionClient | None
        if client is None:
            self._owned_client = OpenAISelectionClient(settings.openai_api_key.get_secret_value())
            self._client: SelectionClient = self._owned_client
        else:
            self._owned_client = None
            self._client = client

    async def aclose(self) -> None:
        if self._owned_client is not None:
            await self._owned_client.aclose()

    async def prepare_chunks(
        self,
        state: WorkflowState,
        execution_fence: int,
    ) -> WorkflowState:
        run_id, source_id, transcript_id = _state_ids(state)
        inputs = await self._repository.get_analysis_inputs(
            run_id, source_id, transcript_id, execution_fence
        )
        transcript_path = self._store.resolve(str(inputs["artifact_path"]))
        if await sha256_file(transcript_path) != inputs["checksum"]:
            raise SourceValidationError("The transcript artifact checksum does not match")
        transcript = _load_transcript(transcript_path)
        words = transcript["words"]
        config = selection_config(inputs["configuration"], self._settings)
        chunks = build_transcript_chunks(
            words,
            chunk_size=config.chunk_size_words,
            overlap=config.chunk_overlap_words,
        )
        manifest = {
            "schemaVersion": CHUNK_MANIFEST_SCHEMA_VERSION,
            "transcriptId": str(transcript_id),
            "transcriptChecksum": str(inputs["checksum"]),
            "configuration": config.as_dict(),
            "chunks": chunks,
        }
        config_hash = configuration_hash(
            {"transcriptChecksum": inputs["checksum"], **config.as_dict()}
        )
        path, checksum = self._store.write_content_addressed(
            self._store.root / "sources" / str(source_id) / "analysis" / config_hash,
            canonical_json(manifest),
            ".chunks.json",
        )
        await self._repository.persist_processing_artifact(
            run_id=run_id,
            source_id=source_id,
            execution_fence=execution_fence,
            artifact_type="transcript_chunks",
            artifact_path=self._store.relative(path),
            checksum=checksum,
            producing_stage="transcriber",
            configuration_hash=config_hash,
            metadata={"chunkCount": len(chunks), "transcriptId": str(transcript_id)},
            event_type="transcript_chunks_prepared",
        )
        return {
            "transcript_chunk_manifest_path": self._store.relative(path),
            "transcript_chunk_manifest_checksum": checksum,
            "analysis_configuration_hash": config_hash,
            "transcript_chunk_count": len(chunks),
            "candidate_hard_ceiling": config.hard_ceiling,
        }

    async def analyze_chunk(
        self,
        state: WorkflowState,
        execution_fence: int,
    ) -> WorkflowState:
        run_id, source_id, _ = _state_ids(state)
        ordinal = state.get("transcript_chunk_cursor", 0)
        manifest = self._load_chunk_manifest(state)
        chunks = manifest["chunks"]
        if ordinal < 0 or ordinal >= len(chunks):
            raise SourceValidationError("The transcript chunk cursor is invalid")
        config_hash = state["analysis_configuration_hash"]
        cached = await self._repository.find_processing_artifact(
            run_id,
            "selection_response",
            config_hash,
            chunk_ordinal=ordinal,
        )
        if cached is not None:
            try:
                cached_path = self._store.resolve(str(cached["path"]))
                if await sha256_file(cached_path) == cached["checksum"]:
                    _load_selection_response(cached_path)
                    return {"transcript_chunk_cursor": ordinal + 1}
            except (ArtifactPathError, SourceValidationError):
                pass

        config = _config_from_manifest(manifest)
        result = await self._client.select(
            model=config.model,
            prompt_revision=config.prompt_revision,
            chunk=chunks[ordinal],
        )
        artifact = {
            "schemaVersion": SELECTION_RESPONSE_SCHEMA_VERSION,
            "provider": config.provider,
            "model": config.model,
            "promptRevision": config.prompt_revision,
            "chunkOrdinal": ordinal,
            "chunk": chunks[ordinal],
            **dict(result),
        }
        path, checksum = self._store.write_content_addressed(
            self._store.root / "sources" / str(source_id) / "analysis" / config_hash,
            canonical_json(artifact),
            ".selection.json",
        )
        await self._repository.persist_processing_artifact(
            run_id=run_id,
            source_id=source_id,
            execution_fence=execution_fence,
            artifact_type="selection_response",
            artifact_path=self._store.relative(path),
            checksum=checksum,
            producing_stage="analyzer",
            configuration_hash=config_hash,
            metadata={
                "chunkOrdinal": ordinal,
                "chunkStartWordIndex": chunks[ordinal]["startWordIndex"],
                "chunkEndWordIndex": chunks[ordinal]["endWordIndex"],
            },
            event_type="transcript_chunk_analyzed",
        )
        return {"transcript_chunk_cursor": ordinal + 1}

    async def finalize_candidates(
        self,
        state: WorkflowState,
        execution_fence: int,
    ) -> WorkflowState:
        run_id, source_id, transcript_id = _state_ids(state)
        inputs = await self._repository.get_analysis_inputs(
            run_id, source_id, transcript_id, execution_fence
        )
        manifest = self._load_chunk_manifest(state)
        transcript_path = self._store.resolve(str(inputs["artifact_path"]))
        transcript_checksum = await sha256_file(transcript_path)
        if (
            transcript_checksum != inputs["checksum"]
            or manifest.get("transcriptChecksum") != inputs["checksum"]
        ):
            raise SourceValidationError("The transcript artifact checksum does not match")
        transcript = _load_transcript(transcript_path)
        words = transcript["words"]
        config = _config_from_manifest(manifest)
        rows = await self._repository.list_processing_artifacts(
            run_id, "selection_response", state["analysis_configuration_hash"]
        )
        if len(rows) != state.get("transcript_chunk_count", 0):
            raise AnalysisRetryableError("Not every transcript chunk has a durable response")
        proposals: list[dict[str, Any]] = []
        for row in rows:
            response_path = self._store.resolve(str(row["path"]))
            if await sha256_file(response_path) != row["checksum"]:
                raise SourceValidationError("A selection response checksum does not match")
            response = _load_selection_response(response_path)
            chunk = response["chunk"]
            for selection in response["structuredOutput"]["candidates"]:
                proposals.append(
                    {
                        **selection,
                        "chunkOrdinal": response["chunkOrdinal"],
                        "chunkStartWordIndex": chunk["startWordIndex"],
                        "chunkEndWordIndex": chunk["endWordIndex"],
                        "rawResponseArtifactPath": str(row["path"]),
                    }
                )
        technical = state.get("source_technical_metadata", inputs.get("technical_metadata"))
        try:
            video_timeline_range = primary_video_timeline_range_ms(technical)
        except MediaTimelineError as error:
            raise SourceValidationError(str(error)) from error
        if config.clip_policy_version == 2:
            await self._complete_endings(
                proposals,
                words,
                config,
                {**inputs, "technical_metadata": technical},
                run_id,
                source_id,
                execution_fence,
            )
        candidates, decisions = evaluate_candidates(
            proposals,
            words,
            config,
            video_timeline_range_ms=video_timeline_range,
        )
        candidate_manifest = {
            "schemaVersion": 1,
            "transcriptId": str(transcript_id),
            "transcriptChecksum": str(inputs["checksum"]),
            "configuration": config.as_dict(),
            "candidateCount": len(candidates),
            "candidates": candidates,
            "validationDecisions": decisions,
        }
        manifest_path, manifest_checksum = self._store.write_content_addressed(
            self._store.root
            / "sources"
            / str(source_id)
            / "analysis"
            / state["analysis_configuration_hash"],
            canonical_json(candidate_manifest),
            ".candidates.json",
        )
        relative_manifest_path = self._store.relative(manifest_path)
        await self._repository.persist_processing_artifact(
            run_id=run_id,
            source_id=source_id,
            execution_fence=execution_fence,
            artifact_type="candidate_manifest",
            artifact_path=relative_manifest_path,
            checksum=manifest_checksum,
            producing_stage="analyzer",
            configuration_hash=state["analysis_configuration_hash"],
            metadata={
                "candidateCount": len(candidates),
                "validationDecisionCount": len(decisions),
            },
            event_type="candidate_manifest_created",
        )
        for candidate in candidates:
            candidate["provenance"]["candidateManifestArtifactPath"] = relative_manifest_path
        await self._repository.persist_candidates(
            run_id=run_id,
            source_id=source_id,
            transcript_id=transcript_id,
            execution_fence=execution_fence,
            candidates=candidates,
            render_configuration=_render_config(inputs["configuration"], self._settings),
        )
        return {
            "selection_finalized": True,
            "preview_candidate_count": len(candidates),
            "candidate_hard_ceiling": state.get("candidate_hard_ceiling", config.hard_ceiling),
        }

    async def _complete_endings(
        self,
        proposals: list[dict[str, Any]],
        words: Sequence[Mapping[str, Any]],
        config: SelectionConfig,
        inputs: Mapping[str, Any],
        run_id: UUID,
        source_id: UUID,
        execution_fence: int,
    ) -> None:
        if not proposals:
            return
        technical = inputs["technical_metadata"]
        configuration = inputs["configuration"]
        audio = select_analysis_audio_stream(
            technical, configuration.get("transcription", {}).get("audioStreamIndex")
        )
        try:
            video_start, video_end = primary_video_timeline_range_ms(technical)
            audio_start, audio_end = stream_timeline_range_ms(technical, audio.stream_index)
        except MediaTimelineError as error:
            raise SourceValidationError(str(error)) from error
        media_start, media_end = max(video_start, audio_start), min(video_end, audio_end)
        source_root = self._settings.source_root.resolve()
        source_path = (source_root / str(inputs["original_path"])).resolve(strict=True)
        if not source_path.is_relative_to(source_root) or not source_path.is_file():
            raise SourceValidationError("The registered source path is outside SOURCE_ROOT")
        before = source_path.stat()
        if (
            before.st_size != int(inputs["file_size_bytes"])
            or await sha256_file(source_path) != inputs["content_hash"]
        ):
            raise SourceValidationError("The registered source content changed")
        configuration = inputs["configuration"]
        source_scenes = None
        if (
            isinstance(configuration, Mapping)
            and configuration.get("effectsPolicyVersion") in {1, 2}
            and validate_effect_settings(configuration.get("rendering", {}))[0] > 0
        ):
            source_scenes = await source_scene_map(
                self._store,
                self._settings.ffmpeg_path,
                source_path,
                source_checksum=str(inputs["content_hash"]),
                video_stream_index=int(technical["primaryVideoStreamIndex"]),
                video_start_ms=video_start,
                video_end_ms=video_end,
                threshold=config.scene_threshold,
            )
        for proposal in proposals:
            try:
                raw_start, raw_end = int(proposal["startWordIndex"]), int(proposal["endWordIndex"])
                if not (
                    0
                    <= int(proposal["chunkStartWordIndex"])
                    <= raw_start
                    < raw_end
                    <= int(proposal["chunkEndWordIndex"])
                    <= len(words)
                ):
                    continue  # The regular validator records invalid input bounds.
            except (KeyError, TypeError, ValueError):
                continue
            start, _ = align_boundaries(
                words,
                raw_start,
                raw_end,
                window=config.boundary_window_words,
                silence_gap_ms=config.silence_gap_ms,
            )
            start_ms = _word_time(words[start], "startMs")
            latest_end = min(media_end, start_ms + config.max_duration_ms)
            if start_ms < media_start or _word_time(words[raw_end - 1], "endMs") > latest_end:
                proposal["endpointRejection"] = (
                    "Selected dialogue exceeds media coverage or maximum duration"
                )
                continue
            try:
                review = await self._endpoint_reviewer.review(
                    model=config.model,
                    transcript_checksum=str(inputs["checksum"]),
                    context=endpoint_context(words, start, raw_end, latest_end_ms=latest_end),
                )
            except EndpointDecisionInvalidError:
                if not self._reject_invalid_endpoints:
                    raise
                # A sample only needs one usable clip. Reject this proposal;
                # never treat an unvalidated endpoint as an accepted boundary.
                proposal["endpointRejection"] = "The clip ending could not be validated"
                continue
            await self._repository.persist_processing_artifact(
                run_id=run_id,
                source_id=source_id,
                execution_fence=execution_fence,
                artifact_type="endpoint_review",
                artifact_path=review.path,
                checksum=review.checksum,
                producing_stage="analyzer",
                configuration_hash=review.configuration_hash,
                metadata={"startWordIndex": start, "proposedEndWordIndex": raw_end},
                event_type="candidate_endpoint_reviewed",
            )
            proposal["endpointReview"] = {"artifactPath": review.path, "reason": review.reason}
            if review.end_word_index is None:
                proposal["endpointRejection"] = review.reason
                continue
            end = review.end_word_index
            speech_end = _word_time(words[end - 1], "endMs")
            next_word = _word_time(words[end], "startMs") if end < len(words) else None
            render_end = trailing_end_ms(
                speech_end,
                requested_ms=config.trailing_footage_ms,
                next_word_start_ms=next_word,
                media_end_ms=media_end,
                maximum_end_ms=latest_end,
            )
            if render_end > speech_end:
                scan_start = max(media_start, speech_end - 250)
                if source_scenes is not None:
                    cuts = [cut - scan_start for cut in source_scenes.boundaries_ms]
                else:
                    cuts = await detect_scenes(
                        self._settings.ffmpeg_path,
                        source_path,
                        scan_start,
                        render_end,
                        config.scene_threshold,
                        int(technical["primaryVideoStreamIndex"]),
                        video_start,
                    )
                render_end = trailing_end_ms(
                    speech_end,
                    requested_ms=config.trailing_footage_ms,
                    next_word_start_ms=next_word,
                    media_end_ms=media_end,
                    maximum_end_ms=latest_end,
                    scene_cuts_ms=[scan_start + cut for cut in cuts],
                )
            proposal.update(
                verifiedStartWordIndex=start, verifiedEndWordIndex=end, renderEndMs=render_end
            )
        after = source_path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise SourceValidationError("The source changed during endpoint verification")

    def volume_guard(self, state: WorkflowState) -> dict[str, Any] | None:
        manifest = self._load_chunk_manifest(state)
        config = _config_from_manifest(manifest)
        count = state.get("preview_candidate_count", 0)
        ceiling = state.get("candidate_hard_ceiling", config.hard_ceiling)
        if count < config.warning_threshold or state.get("candidate_volume_confirmed", False):
            return None
        return {
            "kind": "candidate_volume_confirmation",
            "candidateCount": count,
            "warningThreshold": config.warning_threshold,
            "hardCeiling": ceiling,
            "requiresRaisedCeiling": count > ceiling,
            "message": (
                f"{count} candidates were preserved. Confirm preview rendering"
                + (f" and raise the per-run ceiling to at least {count}" if count > ceiling else "")
                + "."
            ),
        }

    def _load_chunk_manifest(self, state: WorkflowState) -> dict[str, Any]:
        path_value = state.get("transcript_chunk_manifest_path")
        if not path_value:
            raise SourceValidationError("The transcript chunk manifest is missing")
        try:
            content = self._store.resolve(path_value).read_bytes()
            expected_checksum = state.get("transcript_chunk_manifest_checksum")
            if not expected_checksum or sha256_bytes(content) != expected_checksum:
                raise SourceValidationError("The transcript chunk manifest checksum is invalid")
            value = json.loads(content)
        except (OSError, json.JSONDecodeError, ArtifactPathError) as error:
            raise SourceValidationError("The transcript chunk manifest is invalid") from error
        if (
            not isinstance(value, dict)
            or value.get("schemaVersion") != CHUNK_MANIFEST_SCHEMA_VERSION
            or not isinstance(value.get("chunks"), list)
        ):
            raise SourceValidationError("The transcript chunk manifest is invalid")
        return value


def selection_config(configuration: object, settings: Settings) -> SelectionConfig:
    values = configuration if isinstance(configuration, Mapping) else {}
    raw = values.get("selection")
    section = raw if isinstance(raw, Mapping) else {}
    rendering = values.get("rendering", {})
    if not isinstance(rendering, Mapping):
        raise SourceValidationError("The render configuration is invalid")
    try:
        policy = int(values.get("clipPolicyVersion", 1))
        result = SelectionConfig(
            provider="openai",
            model=str(section.get("model", settings.selection_model)).strip(),
            prompt_revision=str(
                section.get("promptRevision", settings.selection_prompt_revision)
            ).strip(),
            chunk_size_words=int(
                section.get("chunkSizeWords", settings.selection_chunk_size_words)
            ),
            chunk_overlap_words=int(
                section.get("chunkOverlapWords", settings.selection_chunk_overlap_words)
            ),
            min_duration_ms=int(section.get("minDurationMs", settings.clip_min_duration_ms)),
            max_duration_ms=int(section.get("maxDurationMs", settings.clip_max_duration_ms)),
            silence_gap_ms=int(section.get("silenceGapMs", settings.selection_silence_gap_ms)),
            boundary_window_words=int(
                section.get("boundaryWindowWords", settings.selection_boundary_window_words)
            ),
            overlap_threshold=float(
                section.get("overlapThreshold", settings.selection_overlap_threshold)
            ),
            warning_threshold=int(
                section.get("warningThreshold", settings.candidate_warning_threshold)
            ),
            hard_ceiling=int(section.get("hardCeiling", settings.candidate_hard_ceiling)),
            clip_policy_version=policy,
            trailing_footage_ms=int(
                rendering.get("trailingFootageMs", settings.trailing_footage_ms)
            )
            if policy == 2
            else 0,
            scene_threshold=float(rendering.get("sceneThreshold", settings.scene_threshold)),
        )
    except (TypeError, ValueError) as error:
        raise SourceValidationError("The transcript selection configuration is invalid") from error
    if (
        result.clip_policy_version not in {1, 2}
        or not 0 <= result.trailing_footage_ms <= 3_000
        or not 0.01 <= result.scene_threshold <= 1
        or not result.model
        or not result.prompt_revision
        or result.chunk_size_words < 200
        or result.chunk_overlap_words < 0
        or result.chunk_overlap_words >= result.chunk_size_words
        or result.min_duration_ms < 1_000
        or result.max_duration_ms <= result.min_duration_ms
        or result.silence_gap_ms < 0
        or result.boundary_window_words < 0
        or not 0.5 <= result.overlap_threshold <= 1
        or result.warning_threshold < 1
        or result.hard_ceiling < result.warning_threshold
    ):
        raise SourceValidationError("The transcript selection configuration is invalid")
    return result


def build_transcript_chunks(
    words: Sequence[Mapping[str, Any]],
    *,
    chunk_size: int,
    overlap: int,
) -> list[dict[str, Any]]:
    if chunk_size <= 0 or overlap < 0 or overlap >= chunk_size:
        raise SourceValidationError("Transcript chunk configuration is invalid")
    chunks: list[dict[str, Any]] = []
    start = 0
    while start < len(words):
        end = min(start + chunk_size, len(words))
        chunks.append(
            {
                "ordinal": len(chunks),
                "startWordIndex": start,
                "endWordIndex": end,
                "text": " ".join(
                    f"[{index}] {str(words[index].get('text', '')).strip()}"
                    for index in range(start, end)
                ),
            }
        )
        if end == len(words):
            break
        start = end - overlap
    return chunks


def validate_and_deduplicate(
    proposals: Sequence[Mapping[str, Any]],
    words: Sequence[Mapping[str, Any]],
    config: SelectionConfig,
) -> list[dict[str, Any]]:
    return evaluate_candidates(proposals, words, config)[0]


def evaluate_candidates(
    proposals: Sequence[Mapping[str, Any]],
    words: Sequence[Mapping[str, Any]],
    config: SelectionConfig,
    *,
    video_timeline_range_ms: tuple[int, int] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    accepted: list[dict[str, Any]] = []
    decisions: list[dict[str, Any]] = []
    for proposal_ordinal, proposal in enumerate(proposals):
        decision: dict[str, Any] = {
            "proposalOrdinal": proposal_ordinal,
            "chunkOrdinal": proposal.get("chunkOrdinal"),
            "rawResponseArtifactPath": proposal.get("rawResponseArtifactPath"),
            "rawStartWordIndex": proposal.get("startWordIndex"),
            "rawEndWordIndex": proposal.get("endWordIndex"),
        }
        try:
            raw_start = int(proposal["startWordIndex"])
            raw_end = int(proposal["endWordIndex"])
            chunk_start = int(proposal["chunkStartWordIndex"])
            chunk_end = int(proposal["chunkEndWordIndex"])
        except (KeyError, TypeError, ValueError):
            decisions.append({**decision, "accepted": False, "reason": "invalid_word_indices"})
            continue
        if not (0 <= chunk_start <= raw_start < raw_end <= chunk_end <= len(words)):
            decisions.append({**decision, "accepted": False, "reason": "out_of_chunk_range"})
            continue
        if config.clip_policy_version == 2:
            decision["endpointReview"] = proposal.get("endpointReview")
            if proposal.get("endpointRejection"):
                decisions.append(
                    {
                        **decision,
                        "accepted": False,
                        "reason": "incomplete_ending",
                        "detail": proposal["endpointRejection"],
                    }
                )
                continue
            if "verifiedEndWordIndex" not in proposal:
                raise SourceValidationError("A candidate is missing semantic endpoint verification")
            start, end = (
                int(proposal["verifiedStartWordIndex"]),
                int(proposal["verifiedEndWordIndex"]),
            )
            if not (0 <= start <= raw_start < raw_end <= end <= len(words)):
                raise SourceValidationError("A verified endpoint has invalid bounds")
        else:
            start, end = align_boundaries(
                words,
                raw_start,
                raw_end,
                window=config.boundary_window_words,
                silence_gap_ms=config.silence_gap_ms,
            )
        start_ms = _word_time(words[start], "startMs")
        speech_end_ms = _word_time(words[end - 1], "endMs")
        end_ms = int(proposal["renderEndMs"]) if config.clip_policy_version == 2 else speech_end_ms
        if end_ms < speech_end_ms:
            raise SourceValidationError("The video interval truncates selected dialogue")
        duration = end_ms - start_ms
        if video_timeline_range_ms is not None and (
            start_ms < video_timeline_range_ms[0] or end_ms > video_timeline_range_ms[1]
        ):
            decisions.append(
                {
                    **decision,
                    "accepted": False,
                    "reason": "outside_primary_video_timeline",
                    "alignedStartWordIndex": start,
                    "alignedEndWordIndex": end,
                    "videoStartMs": video_timeline_range_ms[0],
                    "videoEndMs": video_timeline_range_ms[1],
                }
            )
            continue
        if duration < config.min_duration_ms or duration > config.max_duration_ms:
            decisions.append(
                {
                    **decision,
                    "accepted": False,
                    "reason": "duration_out_of_range",
                    "alignedStartWordIndex": start,
                    "alignedEndWordIndex": end,
                    "durationMs": duration,
                }
            )
            continue
        if end - start < 8 or _speech_coverage(words[start:end], duration) < 0.12:
            decisions.append({**decision, "accepted": False, "reason": "insufficient_speech"})
            continue
        excerpt = " ".join(str(word.get("text", "")).strip() for word in words[start:end]).strip()
        if not excerpt or _looks_context_dependent(excerpt):
            decisions.append({**decision, "accepted": False, "reason": "context_dependent"})
            continue
        selection_reason = str(proposal.get("selectionReason", "")).strip()[:1000]
        hook = str(proposal.get("hook", "")).strip()[:500]
        if not selection_reason or not hook:
            decisions.append({**decision, "accepted": False, "reason": "missing_rationale"})
            continue
        candidate: dict[str, Any] = {
            "startWordIndex": start,
            "endWordIndex": end,
            "startMs": start_ms,
            "endMs": end_ms,
            "transcriptExcerpt": excerpt,
            "selectionReason": selection_reason,
            "hook": hook,
            "topicalTags": _tags(proposal.get("topicalTags")),
            "provenance": {
                "provider": config.provider,
                "model": config.model,
                "promptRevision": config.prompt_revision,
                "chunkOrdinal": proposal.get("chunkOrdinal"),
                "rawResponseArtifactPath": proposal.get("rawResponseArtifactPath"),
                "rawStartWordIndex": raw_start,
                "rawEndWordIndex": raw_end,
            },
            "boundaryMetadata": {
                "rawStartWordIndex": raw_start,
                "rawEndWordIndex": raw_end,
                "startShiftWords": start - raw_start,
                "endShiftWords": end - raw_end,
                "durationMs": duration,
                "speechCoverage": round(_speech_coverage(words[start:end], duration), 4),
                "deduplicationThreshold": config.overlap_threshold,
            },
        }
        if config.clip_policy_version == 2:
            candidate["boundaryMetadata"].update(
                speechEndMs=speech_end_ms,
                trailingFootageMs=end_ms - speech_end_ms,
                endpointReview=proposal["endpointReview"],
                clipPolicyVersion=2,
            )
        duplicate = next(
            (
                prior
                for prior in accepted
                if _overlap_ratio(candidate, prior) >= config.overlap_threshold
            ),
            None,
        )
        if duplicate is None:
            accepted.append(candidate)
            decisions.append(
                {
                    **decision,
                    "accepted": True,
                    "reason": "validated",
                    "alignedStartWordIndex": start,
                    "alignedEndWordIndex": end,
                }
            )
        else:
            decisions.append(
                {
                    **decision,
                    "accepted": False,
                    "reason": "near_duplicate",
                    "duplicateOfStartWordIndex": duplicate["startWordIndex"],
                    "duplicateOfEndWordIndex": duplicate["endWordIndex"],
                }
            )
    accepted.sort(key=lambda item: (item["startMs"], item["endMs"]))
    ordered = [{**candidate, "ordinal": ordinal} for ordinal, candidate in enumerate(accepted)]
    return ordered, decisions


def align_boundaries(
    words: Sequence[Mapping[str, Any]],
    start: int,
    end: int,
    *,
    window: int,
    silence_gap_ms: int,
) -> tuple[int, int]:
    aligned_start = start
    for index in range(start - 1, max(-1, start - window - 1), -1):
        if index < 0:
            break
        gap = _word_time(words[index + 1], "startMs") - _word_time(words[index], "endMs")
        if _sentence_end(str(words[index].get("text", ""))) or gap >= silence_gap_ms:
            aligned_start = index + 1
            break
    aligned_end = end
    for index in range(end - 1, min(len(words), end + window)):
        is_last = index == len(words) - 1
        gap = (
            silence_gap_ms
            if is_last
            else _word_time(words[index + 1], "startMs") - _word_time(words[index], "endMs")
        )
        if _sentence_end(str(words[index].get("text", ""))) or gap >= silence_gap_ms:
            aligned_end = index + 1
            break
    return aligned_start, aligned_end


def _responses_request(
    model: str,
    prompt_revision: str,
    chunk: Mapping[str, Any],
) -> dict[str, Any]:
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "candidates": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "startWordIndex": {"type": "integer"},
                        "endWordIndex": {"type": "integer"},
                        "selectionReason": {"type": "string"},
                        "hook": {"type": "string"},
                        "topicalTags": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                    },
                    "required": [
                        "startWordIndex",
                        "endWordIndex",
                        "selectionReason",
                        "hook",
                        "topicalTags",
                    ],
                },
            }
        },
        "required": ["candidates"],
    }
    instructions = (
        f"Prompt revision: {prompt_revision}. Find every viable, interesting, self-contained "
        "short-form clip in this transcript chunk. Favor recall over selectivity. Include "
        "hooks, useful or surprising claims, complete explanations, stories, debates, questions "
        "with satisfying answers, and complete punchlines. Use the bracketed global word indices. "
        "endWordIndex is exclusive. Do not rank candidates, invent timestamps, or add publishing "
        "metadata. Avoid spans that require missing context."
    )
    return {
        "model": model,
        "store": False,
        "reasoning": {"effort": "low"},
        "input": [
            {"role": "developer", "content": instructions},
            {"role": "user", "content": str(chunk["text"])},
        ],
        "text": {
            "format": {
                "type": "json_schema",
                "name": "clip_candidate_selections",
                "strict": True,
                "schema": schema,
            }
        },
    }


def _response_output_text(response: object) -> str:
    if not isinstance(response, Mapping):
        raise AnalysisRetryableError("OpenAI returned an invalid response")
    output = response.get("output")
    if isinstance(output, list):
        for item in output:
            if not isinstance(item, Mapping):
                continue
            content = item.get("content")
            if not isinstance(content, list):
                continue
            for part in content:
                if isinstance(part, Mapping) and part.get("type") == "output_text":
                    text = part.get("text")
                    if isinstance(text, str):
                        return text
    raise AnalysisRetryableError("OpenAI returned no structured output text")


def _validate_selection_output(value: object) -> None:
    if not isinstance(value, Mapping) or not isinstance(value.get("candidates"), list):
        raise AnalysisRetryableError("The selection output does not match its schema")
    for candidate in value["candidates"]:
        if not isinstance(candidate, Mapping):
            raise AnalysisRetryableError("The selection output contains an invalid candidate")
        required = {
            "startWordIndex": int,
            "endWordIndex": int,
            "selectionReason": str,
            "hook": str,
            "topicalTags": list,
        }
        for field, expected_type in required.items():
            field_value = candidate.get(field)
            if not isinstance(field_value, expected_type) or (
                expected_type is int and isinstance(field_value, bool)
            ):
                raise AnalysisRetryableError(f"The selection output field {field} is invalid")


def _state_ids(state: WorkflowState) -> tuple[UUID, UUID, UUID]:
    try:
        return (
            UUID(state["workflow_run_id"]),
            UUID(state["source_id"]),
            UUID(state["transcript_id"]),
        )
    except (KeyError, ValueError) as error:
        raise SourceValidationError("Workflow analysis state is incomplete") from error


def _load_transcript(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise SourceValidationError("The transcript artifact is invalid") from error
    if not isinstance(value, dict) or not isinstance(value.get("words"), list):
        raise SourceValidationError("The transcript artifact is invalid")
    for index, word in enumerate(value["words"]):
        if not isinstance(word, dict) or word.get("index") != index:
            raise SourceValidationError("The transcript word indices are invalid")
    return value


def _load_selection_response(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise SourceValidationError("A selection response artifact is invalid") from error
    if (
        not isinstance(value, dict)
        or value.get("schemaVersion") != SELECTION_RESPONSE_SCHEMA_VERSION
    ):
        raise SourceValidationError("A selection response artifact is invalid")
    _validate_selection_output(value.get("structuredOutput"))
    return value


def _config_from_manifest(manifest: Mapping[str, Any]) -> SelectionConfig:
    raw = manifest.get("configuration")
    if not isinstance(raw, Mapping):
        raise SourceValidationError("The transcript chunk configuration is invalid")
    if raw.get("processorContractVersion") not in {
        LEGACY_SELECTION_PROCESSOR_CONTRACT_VERSION,
        SELECTION_PROCESSOR_CONTRACT_VERSION,
    }:
        raise SourceValidationError(
            "The transcript-selection processor contract is no longer supported; "
            "start a new workflow run"
        )
    if raw["processorContractVersion"] == SELECTION_PROCESSOR_CONTRACT_VERSION and (
        raw.get("clipPolicyVersion") != 2
        or raw.get("endpointPromptRevision") != ENDPOINT_PROMPT_VERSION
        or not isinstance(raw.get("trailingFootageMs"), int)
        or not 0 <= raw["trailingFootageMs"] <= 3_000
    ):
        raise SourceValidationError("The recorded clip-ending policy is not supported")
    try:
        return SelectionConfig(
            provider=str(raw["provider"]),
            model=str(raw["model"]),
            prompt_revision=str(raw["promptRevision"]),
            chunk_size_words=int(raw["chunkSizeWords"]),
            chunk_overlap_words=int(raw["chunkOverlapWords"]),
            min_duration_ms=int(raw["minDurationMs"]),
            max_duration_ms=int(raw["maxDurationMs"]),
            silence_gap_ms=int(raw["silenceGapMs"]),
            boundary_window_words=int(raw["boundaryWindowWords"]),
            overlap_threshold=float(raw["overlapThreshold"]),
            warning_threshold=int(raw["warningThreshold"]),
            hard_ceiling=int(raw["hardCeiling"]),
            clip_policy_version=2
            if raw["processorContractVersion"] == SELECTION_PROCESSOR_CONTRACT_VERSION
            else 1,
            trailing_footage_ms=int(raw.get("trailingFootageMs", 0)),
            scene_threshold=float(raw.get("sceneThreshold", 0.3)),
        )
    except (KeyError, TypeError, ValueError) as error:
        raise SourceValidationError("The transcript chunk configuration is invalid") from error


def _render_config(configuration: object, settings: Settings) -> dict[str, object]:
    values = configuration if isinstance(configuration, Mapping) else {}
    raw = values.get("rendering")
    section = raw if isinstance(raw, Mapping) else {}
    policy = values.get("clipPolicyVersion", 1)
    framing_mode = str(
        section.get("framingMode", settings.framing_mode if policy == 2 else "center_crop")
    )
    try:
        scene_threshold = float(section.get("sceneThreshold", settings.scene_threshold))
        sample_interval = int(section.get("faceSampleIntervalMs", settings.face_sample_interval_ms))
    except (TypeError, ValueError) as error:
        raise SourceValidationError("The render configuration is invalid") from error
    if (
        framing_mode not in {"center_crop", "single_face_tracking", "fit_blur"}
        or not 0.01 <= scene_threshold <= 1
        or not 100 <= sample_interval <= 5_000
    ):
        raise SourceValidationError("The render configuration is invalid")
    if framing_mode == "single_face_tracking":
        model_path = settings.mediapipe_face_detector_model
        if model_path is None or not model_path.resolve().is_file():
            raise WorkflowUserActionRequiredError(
                "MEDIAPIPE_FACE_DETECTOR_MODEL is required for single-face tracking"
            )
        try:
            model_checksum = sha256_bytes(model_path.resolve().read_bytes())
            mediapipe_version = importlib.metadata.version("mediapipe")
        except (OSError, importlib.metadata.PackageNotFoundError) as error:
            raise WorkflowUserActionRequiredError(
                "The configured MediaPipe face detector is unavailable"
            ) from error
    else:
        model_checksum = None
        mediapipe_version = None
    result: dict[str, object] = {
        "framingMode": framing_mode,
        "sceneThreshold": scene_threshold,
        "faceSampleIntervalMs": sample_interval,
        "captionPreset": "clean-lower-third-v1",
        "preview": {"width": 360, "height": 640, "crf": 28},
        "final": {"width": 1080, "height": 1920, "crf": 20},
    }
    if policy == 2:
        result["clipPolicyVersion"] = 2
    if values.get("effectsPolicyVersion") in {1, 2}:
        try:
            probability, pitch = validate_effect_settings(section)
        except ValueError as error:
            raise SourceValidationError(str(error)) from error
        result.update(
            effectsPolicyVersion=values["effectsPolicyVersion"],
            sceneFlipProbability=probability,
            audioPitchSemitones=pitch,
        )
        if values["effectsPolicyVersion"] == 2:
            try:
                result.update(validate_visual_settings(section))
            except ValueError as error:
                raise SourceValidationError(str(error)) from error
    if values.get("metadataPolicyVersion") == 1:
        result["metadataPolicyVersion"] = 1
        result["metadataModel"] = str(values.get("metadataModel", settings.metadata_model))
    if values.get("brandingPolicyVersion") == 1:
        result["brandingPolicyVersion"] = 1
        for key in ("titleBannerEnabled", "cherbiWatermarkEnabled"):
            enabled = section.get(key, False)
            if not isinstance(enabled, bool):
                raise SourceValidationError("Video branding toggles must be booleans")
            result[key] = enabled
    if values.get("framingPolicyVersion") in {2, 3} and framing_mode == "center_crop":
        # Freeze the preset's zoom in each candidate; historical runs keep full crop.
        scale = (
            section.get("centerCropScale", 0.75) if values["framingPolicyVersion"] == 3 else 0.75
        )
        if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not 0.5 <= scale <= 1:
            raise SourceValidationError("Center crop zoom must be between 50% and 100%")
        result["centerCropScale"] = float(scale)
    if values.get("mediaPolicyVersion") == 2:
        result.update(
            mediaPolicyVersion=2,
            subtitleLanguage="en",
            subtitleModel=selection_config(values, settings).model,
            audioChannels=2,
            audioSampleRate=48_000,
        )
    if model_checksum is not None and mediapipe_version is not None:
        result["faceDetectorModelChecksum"] = model_checksum
        result["mediaPipeVersion"] = mediapipe_version
    return result


def _word_time(word: Mapping[str, Any], field: str) -> int:
    value = word.get(field)
    if not isinstance(value, int) or isinstance(value, bool):
        raise SourceValidationError("The transcript contains invalid word timestamps")
    return value


def _speech_coverage(words: Sequence[Mapping[str, Any]], duration_ms: int) -> float:
    spoken = sum(max(0, _word_time(word, "endMs") - _word_time(word, "startMs")) for word in words)
    return spoken / duration_ms if duration_ms > 0 else 0


def _sentence_end(text: str) -> bool:
    return bool(re.search(r"[.!?][\"')\]]?$", text.strip()))


def _looks_context_dependent(excerpt: str) -> bool:
    normalized = re.sub(r"[^a-z0-9 ]", "", excerpt.casefold()).strip()
    return normalized.startswith(
        ("as i said ", "as i mentioned ", "like i said ", "continuing from ")
    )


def _tags(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value:
        tag = str(item).strip().casefold()[:80]
        if tag and tag not in result:
            result.append(tag)
    return result[:20]


def _overlap_ratio(left: Mapping[str, Any], right: Mapping[str, Any]) -> float:
    start = max(int(left["startWordIndex"]), int(right["startWordIndex"]))
    end = min(int(left["endWordIndex"]), int(right["endWordIndex"]))
    overlap = max(0, end - start)
    union_start = min(int(left["startWordIndex"]), int(right["startWordIndex"]))
    union_end = max(int(left["endWordIndex"]), int(right["endWordIndex"]))
    union = union_end - union_start
    return overlap / union if union else 0
