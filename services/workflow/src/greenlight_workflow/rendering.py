from __future__ import annotations

import importlib.metadata
import json
import math
import os
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from .artifact_store import ArtifactStore, canonical_json, configuration_hash
from .config import Settings
from .graph.state import WorkflowState
from .ingestion import SourceValidationError, sha256_file, stat_file
from .media_process import MediaCommandError, run_media_command
from .media_timeline import MediaTimelineError, stream_timeline_range_ms
from .repository import WorkflowRepository
from .scene_detection import detect_scenes
from .scene_effects import (
    build_audio_filter,
    clip_effects,
    flip_filter,
    source_scene_map,
    validate_effect_manifest,
    validate_effect_settings,
    validate_visual_settings,
    visual_filter,
)
from .scene_metadata import (
    SceneMetadataError,
    SceneMetadataRequest,
    SceneMetadataService,
    video_name_from_path,
)
from .subtitle_translation import SubtitleTranslator
from .video_branding import (
    CHERRY_ICON,
    HEADER_HEIGHT,
    WATERMARK_LAYOUT_VERSION,
    branding_ass,
    branding_filter,
    branding_settings,
    validate_branding,
)
from .workflow_errors import WorkflowDeferredError, WorkflowUserActionRequiredError

RENDER_PROCESSOR_CONTRACT_VERSION = 8
EFFECTS_RENDER_PROCESSOR_CONTRACT_VERSION = 10
VISUAL_EFFECTS_RENDER_PROCESSOR_CONTRACT_VERSION = 11
BRANDING_RENDER_PROCESSOR_CONTRACT_VERSION = 12
BRANDING_RENDER_DECISION_SCHEMA_VERSION = 3
CENTER_CROP_RENDER_PROCESSOR_CONTRACT_VERSION = 9
FRAMING_RENDER_PROCESSOR_CONTRACT_VERSION = 6
LEGACY_RENDER_PROCESSOR_CONTRACT_VERSION = 5
RENDER_DECISION_SCHEMA_VERSION = 1
EFFECTS_RENDER_DECISION_SCHEMA_VERSION = 2
SCENE_ARTIFACT_SCHEMA_VERSION = 1
FRAMING_ARTIFACT_SCHEMA_VERSION = 1
CAPTION_PRESET_VERSION = "clean-lower-third-v1"


@dataclass(frozen=True)
class ReviewedRenderDecision:
    preview_artifact_id: UUID
    preview_checksum: str
    preview_configuration_hash: str
    scenes: list[int]
    framing: dict[str, Any]
    caption_path: Path
    artifact_references: dict[str, dict[str, str]]
    effects: dict[str, Any] = field(default_factory=dict)
    branding: dict[str, Any] = field(default_factory=dict)
    branding_path: Path | None = None
    icon_path: Path | None = None


class RenderingService:
    def __init__(
        self,
        settings: Settings,
        repository: WorkflowRepository,
        *,
        scene_metadata: SceneMetadataService | None = None,
    ) -> None:
        self._settings = settings
        self._repository = repository
        self._store = ArtifactStore(settings.work_root)
        self._scene_metadata = scene_metadata or SceneMetadataService(settings)
        self._subtitle_translator = SubtitleTranslator(
            settings.openai_api_key.get_secret_value(), self._store
        )
        self._source_root = settings.source_root.resolve()
        self._validated_sources: dict[Path, tuple[int, int, str]] = {}

    async def render_preview(
        self,
        state: WorkflowState,
        execution_fence: int,
    ) -> WorkflowState:
        return await self._render_next(state, execution_fence, final=False)

    async def render_final(
        self,
        state: WorkflowState,
        execution_fence: int,
    ) -> WorkflowState:
        return await self._render_next(state, execution_fence, final=True)

    def for_repository(self, repository: WorkflowRepository) -> RenderingService:
        """Share source-identity validation across separately fenced clip jobs."""
        service = RenderingService(self._settings, repository, scene_metadata=self._scene_metadata)
        service._validated_sources = self._validated_sources
        return service

    async def render_sample(
        self,
        *,
        run_id: UUID,
        source_id: UUID,
        execution_fence: int,
        candidate: Mapping[str, Any],
        final_quality: bool,
    ) -> None:
        """Use the preview path with a sample repository; never register a final/upload."""
        configuration = _render_configuration(candidate.get("render_configuration"))
        if final_quality:
            configuration["preview"] = dict(configuration["final"])
        candidate = {**candidate, "render_configuration": configuration}
        if configuration.get("brandingPolicyVersion") == 1 and configuration["titleBannerEnabled"]:
            candidate = await self._ensure_scene_metadata(
                run_id, source_id, execution_fence, candidate, configuration
            )
        await self._render_candidate(
            run_id=run_id,
            source_id=source_id,
            execution_fence=execution_fence,
            candidate=candidate,
            source_technical_metadata=candidate.get("technical_metadata"),
            final=False,
        )

    async def _render_next(
        self,
        state: WorkflowState,
        execution_fence: int,
        *,
        final: bool,
    ) -> WorkflowState:
        run_id = UUID(state["workflow_run_id"])
        source_id = UUID(state["source_id"])
        cursor = int(
            state.get("approved_clip_cursor", 0)
            if final
            else state.get("preview_candidate_cursor", 0)
        )
        count = await self._repository.count_render_candidates(
            run_id,
            source_id,
            execution_fence,
            approved_only=final,
        )
        if cursor >= count:
            if final:
                return {"approved_clip_cursor": count, "approved_clip_count": count}
            return {"preview_candidate_cursor": count, "preview_candidate_count": count}
        candidate = await self._repository.get_render_candidate(
            run_id,
            source_id,
            execution_fence,
            cursor,
            approved_only=final,
        )
        if candidate is None:
            raise SourceValidationError("The next render candidate is unavailable")
        render_config = _render_configuration(candidate.get("render_configuration"))
        needs_banner = (
            not final
            and render_config.get("brandingPolicyVersion") == 1
            and render_config["titleBannerEnabled"]
        )
        if needs_banner:
            candidate = await self._ensure_scene_metadata(
                run_id, source_id, execution_fence, candidate, render_config
            )
        await self._render_candidate(
            run_id=run_id,
            source_id=source_id,
            execution_fence=execution_fence,
            candidate=candidate,
            source_technical_metadata=state.get("source_technical_metadata"),
            final=final,
        )
        if final:
            return {"approved_clip_cursor": cursor + 1, "approved_clip_count": count}
        if not needs_banner:
            await self._ensure_scene_metadata(
                run_id, source_id, execution_fence, candidate, render_config
            )
        return {"preview_candidate_cursor": cursor + 1, "preview_candidate_count": count}

    async def _ensure_scene_metadata(
        self,
        run_id: UUID,
        source_id: UUID,
        execution_fence: int,
        candidate: Mapping[str, Any],
        render_config: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        saved = candidate.get("publication_metadata") or {}
        if render_config.get("metadataPolicyVersion") == 1 and not (
            "title" in saved or "description" in saved
        ):
            try:
                metadata = await self._scene_metadata.generate(
                    SceneMetadataRequest(
                        videoName=video_name_from_path(str(candidate["original_path"])),
                        subtitles=str(candidate["transcript_excerpt"]),
                    ),
                    model=str(render_config["metadataModel"]),
                )
            except SceneMetadataError as error:
                if error.requires_user_action:
                    raise WorkflowUserActionRequiredError(str(error)) from error
                raise WorkflowDeferredError(str(error), retry_after_seconds=30) from error
            await self._repository.persist_generated_metadata(
                run_id=run_id,
                source_id=source_id,
                execution_fence=execution_fence,
                candidate_id=UUID(str(candidate["id"])),
                metadata=metadata.model_dump(),
            )
            return {**candidate, "publication_metadata": {**saved, **metadata.model_dump()}}
        return candidate

    async def _render_candidate(
        self,
        *,
        run_id: UUID,
        source_id: UUID,
        execution_fence: int,
        candidate: Mapping[str, Any],
        source_technical_metadata: object,
        final: bool,
    ) -> None:
        candidate_id = UUID(str(candidate["id"]))
        render_config = _render_configuration(candidate.get("render_configuration"))
        metadata = (
            source_technical_metadata
            if isinstance(source_technical_metadata, Mapping)
            else candidate.get("technical_metadata")
        )
        technical = metadata if isinstance(metadata, Mapping) else {}
        video_index = int(technical.get("primaryVideoStreamIndex", 0))
        video_timeline_offset_ms = _video_timeline_offset_ms(technical)
        audio_index = _render_audio_stream_index(candidate.get("configuration"), technical)
        start_ms = int(candidate["start_ms"])
        end_ms = int(candidate["end_ms"])
        if end_ms <= start_ms:
            raise SourceValidationError("The candidate render boundaries are invalid")
        try:
            video_start_ms, video_end_ms = stream_timeline_range_ms(
                technical,
                video_index,
            )
        except MediaTimelineError as error:
            raise SourceValidationError(str(error)) from error
        if start_ms < video_start_ms or end_ms > video_end_ms:
            raise SourceValidationError(
                "The candidate is not fully covered by the selected video stream"
            )
        render_identity = {
            "processorContractVersion": (
                BRANDING_RENDER_PROCESSOR_CONTRACT_VERSION
                if render_config.get("brandingPolicyVersion") == 1
                else VISUAL_EFFECTS_RENDER_PROCESSOR_CONTRACT_VERSION
                if render_config.get("effectsPolicyVersion") == 2
                else EFFECTS_RENDER_PROCESSOR_CONTRACT_VERSION
                if render_config.get("effectsPolicyVersion") == 1
                else CENTER_CROP_RENDER_PROCESSOR_CONTRACT_VERSION
                if "centerCropScale" in render_config
                else RENDER_PROCESSOR_CONTRACT_VERSION
                if render_config.get("mediaPolicyVersion") == 2
                else FRAMING_RENDER_PROCESSOR_CONTRACT_VERSION
                if render_config.get("clipPolicyVersion", 1) == 2
                else LEGACY_RENDER_PROCESSOR_CONTRACT_VERSION
            ),
            "candidateId": str(candidate_id),
            "startMs": start_ms,
            "endMs": end_ms,
            "videoStreamIndex": video_index,
            "audioStreamIndex": audio_index,
            "render": render_config,
        }
        branding: dict[str, Any] = {}
        branding_path: Path | None = None
        icon_path: Path | None = None
        if not final and render_config.get("brandingPolicyVersion") == 1:
            branding = {
                "schemaVersion": 1,
                "watermarkLayoutVersion": WATERMARK_LAYOUT_VERSION,
                **branding_settings(render_config),
                "bannerTitle": None,
                "iconChecksum": None,
            }
            if branding["titleBannerEnabled"]:
                saved_metadata = candidate.get("publication_metadata") or {}
                title = saved_metadata.get("title")
                if not isinstance(title, str) or not title.strip():
                    raise SourceValidationError("The title banner requires a generated clip title")
                try:
                    branding["bannerTitle"] = await self._scene_metadata.banner_title(
                        title, model=str(render_config["metadataModel"])
                    )
                except SceneMetadataError as error:
                    if error.requires_user_action:
                        raise WorkflowUserActionRequiredError(str(error)) from error
                    raise WorkflowDeferredError(str(error), retry_after_seconds=30) from error
            if branding["cherbiWatermarkEnabled"]:
                icon_path, icon_checksum = self._store.write_content_addressed(
                    self._store.root / "branding-assets", CHERRY_ICON.read_bytes(), ".png"
                )
                branding["iconChecksum"] = icon_checksum
            validate_branding(branding)
            render_identity["branding"] = branding
        reviewed_decision: ReviewedRenderDecision | None = None
        if final:
            try:
                approved_preview_artifact_id = UUID(str(candidate["approved_preview_artifact_id"]))
                approved_preview_checksum = str(candidate["approved_preview_checksum"])
            except (KeyError, TypeError, ValueError) as error:
                raise SourceValidationError(
                    "The approved candidate is not bound to a reviewed preview"
                ) from error
            reviewed_decision = await self._load_reviewed_render_decision(
                run_id,
                candidate_id,
                preview_artifact_id=approved_preview_artifact_id,
                expected_preview_checksum=approved_preview_checksum,
            )
            if render_config.get("effectsPolicyVersion") in {1, 2} and (
                not reviewed_decision.effects
                or reviewed_decision.effects.get("startMs") != start_ms
                or reviewed_decision.effects.get("endMs") != end_ms
            ):
                raise SourceValidationError("The approved preview has no matching effects decision")
            if (
                render_config.get("effectsPolicyVersion") == 2
                and reviewed_decision.effects.get("schemaVersion") != 2
            ):
                raise SourceValidationError("The approved preview has no visual effects decision")
            if render_config.get("brandingPolicyVersion") == 1 and not reviewed_decision.branding:
                raise SourceValidationError("The approved preview has no branding decision")
            config_hash = configuration_hash(
                {
                    **render_identity,
                    "renderPurpose": "final",
                    "reviewedPreviewArtifactId": str(reviewed_decision.preview_artifact_id),
                    "reviewedPreviewChecksum": reviewed_decision.preview_checksum,
                    "reviewedPreviewConfigurationHash": (
                        reviewed_decision.preview_configuration_hash
                    ),
                }
            )
        else:
            config_hash = configuration_hash(render_identity)
        artifact_type = "final_video" if final else "preview_video"
        cached = await self._repository.find_processing_artifact(
            run_id,
            artifact_type,
            config_hash,
            clip_candidate_id=candidate_id,
        )
        if cached is not None:
            try:
                cached_path = self._store.resolve(str(cached["path"]))
                if await sha256_file(cached_path) == cached["checksum"]:
                    if not final:
                        await self._load_reviewed_render_decision(
                            run_id,
                            candidate_id,
                            preview=cached,
                        )
                    return
            except (OSError, RuntimeError):
                pass

        source_path = self._resolve_source(str(candidate["original_path"]))
        source_stat = await self._validate_source(source_path, candidate)
        clip_root = self._store.root / "clips" / str(candidate_id) / config_hash
        if reviewed_decision is not None:
            scenes = reviewed_decision.scenes
            framing = reviewed_decision.framing
            caption_path = reviewed_decision.caption_path
            sidecar_references = reviewed_decision.artifact_references
            effects = reviewed_decision.effects
            branding = reviewed_decision.branding
            branding_path = reviewed_decision.branding_path
            icon_path = reviewed_decision.icon_path
        else:
            transcript_path = self._store.resolve(str(candidate["transcript_artifact_path"]))
            if await sha256_file(transcript_path) != candidate["transcript_checksum"]:
                raise SourceValidationError("The transcript artifact checksum does not match")
            transcript = _load_transcript(transcript_path)
            words = transcript["words"][
                int(candidate["start_word_index"]) : int(candidate["end_word_index"])
            ]
            source_scenes = None
            effects = {}
            if render_config.get("effectsPolicyVersion") in {1, 2}:
                probability, pitch = validate_effect_settings(render_config)
                if probability:
                    source_scenes = await source_scene_map(
                        self._store,
                        self._settings.ffmpeg_path,
                        source_path,
                        source_checksum=str(candidate["content_hash"]),
                        video_stream_index=video_index,
                        video_start_ms=video_start_ms,
                        video_end_ms=video_end_ms,
                        threshold=float(render_config["sceneThreshold"]),
                    )
                effects = clip_effects(
                    self._store,
                    run_id=run_id,
                    start_ms=start_ms,
                    end_ms=end_ms,
                    probability=probability,
                    pitch=pitch,
                    scenes=source_scenes,
                    video_start_ms=video_start_ms,
                    video_end_ms=video_end_ms,
                    visual_settings=render_config
                    if render_config["effectsPolicyVersion"] == 2
                    else None,
                )
            if source_scenes is not None:
                scenes = [
                    cut - start_ms for cut in source_scenes.boundaries_ms if start_ms < cut < end_ms
                ]
            else:
                scenes = await self._detect_scenes(
                    source_path,
                    start_ms,
                    end_ms,
                    float(render_config["sceneThreshold"]),
                    video_index,
                    video_timeline_offset_ms,
                )
            scene_path, scene_checksum = self._store.write_content_addressed(
                clip_root / "scenes",
                canonical_json(
                    {
                        "schemaVersion": SCENE_ARTIFACT_SCHEMA_VERSION,
                        "threshold": render_config["sceneThreshold"],
                        "boundariesMs": scenes,
                    }
                ),
                ".json",
            )
            framing = await self._build_framing(
                source_path,
                start_ms,
                end_ms,
                scenes,
                render_config,
                video_index,
            )
            framing_path, framing_checksum = self._store.write_content_addressed(
                clip_root / "framing",
                canonical_json(framing),
                ".json",
            )
            if render_config.get("subtitleLanguage") == "en":
                cues = caption_cues(words)
                # Whole-source language detection cannot rule out foreign dialogue
                # in this clip (including languages written with Latin letters).
                if cues:
                    translated = await self._subtitle_translator.translate(
                        cues,
                        model=str(render_config["subtitleModel"]),
                        transcript_checksum=str(candidate["transcript_checksum"]),
                        source_language=transcript.get("language"),
                    )
                    cues = translated.cues
                    await self._repository.persist_processing_artifact(
                        run_id=run_id,
                        source_id=source_id,
                        execution_fence=execution_fence,
                        clip_candidate_id=candidate_id,
                        artifact_type="caption_translation",
                        artifact_path=translated.path,
                        checksum=translated.checksum,
                        producing_stage="previewer",
                        configuration_hash=config_hash,
                        metadata={"language": "en", "model": render_config["subtitleModel"]},
                        event_type="english_subtitles_created",
                    )
                captions = build_ass_from_cues(cues, clip_start_ms=start_ms, wrap=True)
            else:
                captions = build_ass_captions(words, clip_start_ms=start_ms)
            caption_path, caption_checksum = self._store.write_content_addressed(
                clip_root / "captions",
                captions.encode("utf-8"),
                ".ass",
            )
            sidecars: list[tuple[str, Path, str, Mapping[str, Any]]] = [
                (
                    "scene_manifest",
                    scene_path,
                    scene_checksum,
                    {"sceneCount": len(scenes)},
                ),
                (
                    "framing_manifest",
                    framing_path,
                    framing_checksum,
                    {"mode": framing["mode"]},
                ),
                (
                    "captions_ass",
                    caption_path,
                    caption_checksum,
                    {"preset": CAPTION_PRESET_VERSION},
                ),
            ]
            sidecar_references = {}
            if effects:
                effects_path, effects_checksum = self._store.write_content_addressed(
                    clip_root / "effects", canonical_json(effects), ".json"
                )
                sidecars.append(("effects_manifest", effects_path, effects_checksum, {}))
            if branding:
                branding_manifest_path, branding_checksum = self._store.write_content_addressed(
                    clip_root / "branding", canonical_json(branding), ".json"
                )
                branding_path, branding_ass_checksum = self._store.write_content_addressed(
                    clip_root / "branding",
                    branding_ass(branding, end_ms - start_ms).encode(),
                    ".ass",
                )
                sidecars.extend(
                    [
                        ("branding_manifest", branding_manifest_path, branding_checksum, {}),
                        ("branding_ass", branding_path, branding_ass_checksum, {}),
                    ]
                )
                if icon_path is not None:
                    sidecars.append(("branding_icon", icon_path, branding["iconChecksum"], {}))
            for sidecar_type, sidecar_path, checksum, sidecar_metadata in sidecars:
                artifact_path = self._store.relative(sidecar_path)
                artifact_id = await self._repository.persist_processing_artifact(
                    run_id=run_id,
                    source_id=source_id,
                    execution_fence=execution_fence,
                    clip_candidate_id=candidate_id,
                    artifact_type=sidecar_type,
                    artifact_path=artifact_path,
                    checksum=checksum,
                    producing_stage="previewer",
                    configuration_hash=config_hash,
                    metadata=sidecar_metadata,
                    event_type=f"{sidecar_type}_created",
                )
                sidecar_references[sidecar_type] = {
                    "artifactId": str(artifact_id),
                    "path": artifact_path,
                    "checksum": checksum,
                }

        profile = render_config["final" if final else "preview"]
        output_width = int(profile["width"])
        output_height = int(profile["height"])
        temporary = self._store.prepare(
            clip_root / artifact_type / f".{run_id}.{uuid4().hex}.tmp.mp4"
        )
        video_filter = build_video_filter(
            framing,
            caption_path,
            width=output_width,
            height=output_height,
            video_start_delay_ms=max(0, video_timeline_offset_ms - start_ms),
            flip_intervals_ms=effects.get("flipIntervalsMs", []),
            visual_effects=effects,
            branding=branding,
            branding_path=branding_path,
            icon_path=icon_path,
        )
        arguments = [
            self._settings.ffmpeg_path,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            _seconds(start_ms),
            "-t",
            _seconds(end_ms - start_ms),
            "-i",
            str(source_path),
            "-map",
            f"0:{video_index}",
            "-map",
            f"0:{audio_index}",
            # Input -t limits media packets, but chapter metadata can still span
            # the full source and create a long MP4 chapter track. Clips have
            # their own timeline; do not inherit the source video's chapters.
            "-map_chapters",
            "-1",
            "-vf",
            video_filter,
            "-af",
            build_audio_filter(effects.get("audioPitchSemitones", 0)),
            "-c:v",
            "libx264",
            "-preset",
            "medium" if final else "veryfast",
            "-crf",
            str(profile["crf"]),
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            *(
                ["-ac", "2", "-ar", "48000", "-profile:a", "aac_low"]
                if render_config.get("mediaPolicyVersion") == 2
                else []
            ),
            "-b:a",
            "192k" if final else "128k",
            "-movflags",
            "+faststart",
            "-y",
            str(temporary),
        ]
        try:
            await run_media_command(arguments)
            final_source_stat = stat_file(source_path)
            if (
                final_source_stat.st_size != source_stat.st_size
                or final_source_stat.st_mtime_ns != source_stat.st_mtime_ns
            ):
                raise SourceValidationError("The source changed while a clip was being rendered")
            rendered_metadata = await self._probe_rendered_media(
                temporary,
                expected_width=output_width,
                expected_height=output_height,
                expected_duration_ms=end_ms - start_ms,
            )
            if render_config.get("mediaPolicyVersion") == 2 and (
                rendered_metadata.get("audioChannels") != 2
                or rendered_metadata.get("audioSampleRate") != 48_000
            ):
                raise SourceValidationError("The rendered audio must be stereo AAC at 48 kHz")
            checksum = await sha256_file(temporary)
            output = self._store.prepare(clip_root / artifact_type / f"{checksum}.mp4")
            if output.exists():
                if await sha256_file(output) != checksum:
                    raise SourceValidationError("An immutable render path has invalid content")
                temporary.unlink(missing_ok=True)
            else:
                os.replace(temporary, output)
        finally:
            temporary.unlink(missing_ok=True)
        decision_metadata: dict[str, object]
        if reviewed_decision is None:
            decision_metadata = {
                "renderDecision": {
                    "schemaVersion": (
                        BRANDING_RENDER_DECISION_SCHEMA_VERSION
                        if branding
                        else EFFECTS_RENDER_DECISION_SCHEMA_VERSION
                        if effects
                        else RENDER_DECISION_SCHEMA_VERSION
                    ),
                    "artifacts": sidecar_references,
                }
            }
        else:
            decision_metadata = {
                "reviewedPreviewArtifactId": str(reviewed_decision.preview_artifact_id),
                "reviewedPreviewChecksum": reviewed_decision.preview_checksum,
                "reviewedPreviewConfigurationHash": (reviewed_decision.preview_configuration_hash),
                "reviewedRenderDecision": {
                    "schemaVersion": (
                        BRANDING_RENDER_DECISION_SCHEMA_VERSION
                        if branding
                        else EFFECTS_RENDER_DECISION_SCHEMA_VERSION
                        if effects
                        else RENDER_DECISION_SCHEMA_VERSION
                    ),
                    "artifacts": sidecar_references,
                },
            }
        await self._repository.persist_processing_artifact(
            run_id=run_id,
            source_id=source_id,
            execution_fence=execution_fence,
            clip_candidate_id=candidate_id,
            artifact_type=artifact_type,
            artifact_path=self._store.relative(output),
            checksum=checksum,
            producing_stage="finalizer" if final else "previewer",
            configuration_hash=config_hash,
            metadata={
                **rendered_metadata,
                "framingMode": framing["mode"],
                "bannerTitle": branding.get("bannerTitle"),
                "ffmpegArguments": arguments[:-1] + ["<artifact>"],
                **decision_metadata,
            },
            event_type="final_render_completed" if final else "preview_render_completed",
        )

    async def _load_reviewed_render_decision(
        self,
        run_id: UUID,
        candidate_id: UUID,
        *,
        preview: Mapping[str, Any] | None = None,
        preview_artifact_id: UUID | None = None,
        expected_preview_checksum: str | None = None,
    ) -> ReviewedRenderDecision:
        if preview is None:
            if preview_artifact_id is None or expected_preview_checksum is None:
                raise SourceValidationError(
                    "The approved candidate is not bound to a reviewed preview"
                )
            preview = await self._repository.get_candidate_artifact(
                run_id,
                candidate_id,
                preview_artifact_id,
                "preview_video",
            )
        if preview is None:
            raise SourceValidationError("The approved candidate has no reviewed preview")
        try:
            preview_id = UUID(str(preview["id"]))
            preview_checksum = str(preview["checksum"])
            preview_configuration_hash = str(preview["configuration_hash"])
            preview_path = self._store.resolve(str(preview["path"]))
        except (KeyError, ValueError, RuntimeError) as error:
            raise SourceValidationError("The reviewed preview artifact is invalid") from error
        if expected_preview_checksum is not None and preview_checksum != expected_preview_checksum:
            raise SourceValidationError(
                "The approved preview checksum does not match its durable record"
            )
        if await sha256_file(preview_path) != preview_checksum:
            raise SourceValidationError("The reviewed preview checksum does not match")
        preview_metadata = preview.get("metadata")
        render_decision = (
            preview_metadata.get("renderDecision")
            if isinstance(preview_metadata, Mapping)
            else None
        )
        if (
            not isinstance(render_decision, Mapping)
            or render_decision.get("schemaVersion")
            not in {
                RENDER_DECISION_SCHEMA_VERSION,
                EFFECTS_RENDER_DECISION_SCHEMA_VERSION,
                BRANDING_RENDER_DECISION_SCHEMA_VERSION,
            }
            or not isinstance(render_decision.get("artifacts"), Mapping)
        ):
            raise SourceValidationError(
                "The reviewed preview does not contain a supported render decision"
            )
        raw_references = render_decision["artifacts"]
        assert isinstance(raw_references, Mapping)
        references: dict[str, dict[str, str]] = {}
        paths: dict[str, Path] = {}
        artifact_types = ["scene_manifest", "framing_manifest", "captions_ass"]
        if render_decision.get("schemaVersion") == EFFECTS_RENDER_DECISION_SCHEMA_VERSION or (
            render_decision.get("schemaVersion") == BRANDING_RENDER_DECISION_SCHEMA_VERSION
            and "effects_manifest" in raw_references
        ):
            artifact_types.append("effects_manifest")
        if render_decision.get("schemaVersion") == BRANDING_RENDER_DECISION_SCHEMA_VERSION:
            artifact_types.extend(["branding_manifest", "branding_ass"])
            if "branding_icon" in raw_references:
                artifact_types.append("branding_icon")
        for artifact_type in artifact_types:
            reference = raw_references.get(artifact_type)
            if not isinstance(reference, Mapping):
                raise SourceValidationError("The reviewed render decision is incomplete")
            try:
                artifact_id = UUID(str(reference["artifactId"]))
                artifact_path = str(reference["path"])
                artifact_checksum = str(reference["checksum"])
            except (KeyError, ValueError) as error:
                raise SourceValidationError("The reviewed render decision is invalid") from error
            durable = await self._repository.get_candidate_artifact(
                run_id,
                candidate_id,
                artifact_id,
                artifact_type,
            )
            if (
                durable is None
                or durable.get("path") != artifact_path
                or durable.get("checksum") != artifact_checksum
                or durable.get("configuration_hash") != preview_configuration_hash
            ):
                raise SourceValidationError(
                    "A reviewed render-decision artifact does not match its durable record"
                )
            path = self._store.resolve(artifact_path)
            if await sha256_file(path) != artifact_checksum:
                raise SourceValidationError(
                    "A reviewed render-decision artifact checksum does not match"
                )
            references[artifact_type] = {
                "artifactId": str(artifact_id),
                "path": artifact_path,
                "checksum": artifact_checksum,
            }
            paths[artifact_type] = path

        scenes_value = _load_json_artifact(paths["scene_manifest"], "scene manifest")
        boundaries = scenes_value.get("boundariesMs")
        if (
            scenes_value.get("schemaVersion") != SCENE_ARTIFACT_SCHEMA_VERSION
            or not isinstance(boundaries, list)
            or not all(
                isinstance(value, int) and not isinstance(value, bool) for value in boundaries
            )
        ):
            raise SourceValidationError("The reviewed scene manifest is invalid")
        framing_value = _load_json_artifact(paths["framing_manifest"], "framing manifest")
        if (
            framing_value.get("schemaVersion") != FRAMING_ARTIFACT_SCHEMA_VERSION
            or framing_value.get("mode") not in {"center_crop", "single_face_tracking", "fit_blur"}
            or not isinstance(framing_value.get("samples"), list)
        ):
            raise SourceValidationError("The reviewed framing manifest is invalid")
        _center_crop_scale(framing_value)
        try:
            caption_text = paths["captions_ass"].read_text(encoding="utf-8")
        except OSError as error:
            raise SourceValidationError("The reviewed caption artifact is invalid") from error
        if "[Events]" not in caption_text or "Style: LowerThird" not in caption_text:
            raise SourceValidationError("The reviewed caption artifact is invalid")
        effects = (
            validate_effect_manifest(_load_json_artifact(paths["effects_manifest"], "effects"))
            if "effects_manifest" in paths
            else {}
        )
        branding = (
            validate_branding(_load_json_artifact(paths["branding_manifest"], "branding"))
            if "branding_manifest" in paths
            else {}
        )
        if branding.get("cherbiWatermarkEnabled") and (
            "branding_icon" not in references
            or references["branding_icon"]["checksum"] != branding["iconChecksum"]
        ):
            raise SourceValidationError("The reviewed Cherbi icon does not match")
        return ReviewedRenderDecision(
            preview_artifact_id=preview_id,
            preview_checksum=preview_checksum,
            preview_configuration_hash=preview_configuration_hash,
            scenes=list(boundaries),
            framing=dict(framing_value),
            caption_path=paths["captions_ass"],
            artifact_references=references,
            effects=effects,
            branding=branding,
            branding_path=paths.get("branding_ass"),
            icon_path=paths.get("branding_icon"),
        )

    async def _probe_rendered_media(
        self,
        path: Path,
        *,
        expected_width: int,
        expected_height: int,
        expected_duration_ms: int,
    ) -> dict[str, object]:
        result = await run_media_command(
            [
                self._settings.ffprobe_path,
                "-v",
                "error",
                "-show_format",
                "-show_streams",
                "-count_packets",
                "-of",
                "json",
                str(path),
            ],
            timeout_seconds=120,
        )
        try:
            payload = json.loads(result.stdout)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise SourceValidationError("ffprobe returned invalid rendered-media JSON") from error
        return validate_rendered_media(
            payload,
            expected_width=expected_width,
            expected_height=expected_height,
            expected_duration_ms=expected_duration_ms,
        )

    async def _detect_scenes(
        self,
        source_path: Path,
        start_ms: int,
        end_ms: int,
        threshold: float,
        video_stream_index: int,
        video_timeline_offset_ms: int,
    ) -> list[int]:
        return await detect_scenes(
            self._settings.ffmpeg_path,
            source_path,
            start_ms,
            end_ms,
            threshold,
            video_stream_index,
            video_timeline_offset_ms,
        )

    async def _build_framing(
        self,
        source_path: Path,
        start_ms: int,
        end_ms: int,
        scenes: list[int],
        render_config: Mapping[str, Any],
        video_stream_index: int,
    ) -> dict[str, Any]:
        requested = str(render_config["framingMode"])
        if requested != "single_face_tracking":
            return {
                "schemaVersion": FRAMING_ARTIFACT_SCHEMA_VERSION,
                "requestedMode": requested,
                "mode": requested,
                "fallbackReason": None,
                "scenesMs": scenes,
                "samples": [],
                **(
                    {"centerCropScale": _center_crop_scale(render_config)}
                    if requested == "center_crop" and "centerCropScale" in render_config
                    else {}
                ),
            }
        model_path = self._settings.mediapipe_face_detector_model
        if model_path is None or not model_path.resolve().is_file():
            raise WorkflowUserActionRequiredError(
                "MEDIAPIPE_FACE_DETECTOR_MODEL is unavailable for single-face tracking"
            )
        expected_model_checksum = render_config.get("faceDetectorModelChecksum")
        if not isinstance(expected_model_checksum, str) or (
            await sha256_file(model_path.resolve()) != expected_model_checksum
        ):
            raise WorkflowUserActionRequiredError(
                "The MediaPipe face detector changed after this run was configured"
            )
        expected_mediapipe_version = render_config.get("mediaPipeVersion")
        try:
            current_mediapipe_version = importlib.metadata.version("mediapipe")
        except importlib.metadata.PackageNotFoundError as error:
            raise WorkflowUserActionRequiredError("MediaPipe is unavailable") from error
        if expected_mediapipe_version != current_mediapipe_version:
            raise WorkflowUserActionRequiredError(
                "The MediaPipe version changed after this run was configured"
            )
        proxy_path = self._store.prepare(
            self._store.root / "temporary" / f".framing.{uuid4().hex}.mp4"
        )
        try:
            await run_media_command(
                [
                    self._settings.ffmpeg_path,
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-ss",
                    _seconds(start_ms),
                    "-t",
                    _seconds(end_ms - start_ms),
                    "-i",
                    str(source_path),
                    "-map",
                    f"0:{video_stream_index}",
                    "-an",
                    "-vf",
                    "setpts=PTS-STARTPTS,scale=w='min(640,2*trunc(iw/2))':h=-2",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    "-crf",
                    "30",
                    "-pix_fmt",
                    "yuv420p",
                    "-y",
                    str(proxy_path),
                ],
                timeout_seconds=max(120, (end_ms - start_ms) / 1000 * 4),
            )
            result = await run_media_command(
                [
                    sys.executable,
                    "-m",
                    "greenlight_workflow.framing_worker",
                    "--source",
                    str(proxy_path),
                    "--start-ms",
                    "0",
                    "--end-ms",
                    str(end_ms - start_ms),
                    "--sample-interval-ms",
                    str(render_config["faceSampleIntervalMs"]),
                    "--scenes-json",
                    json.dumps(scenes, separators=(",", ":")),
                    "--model",
                    str(model_path),
                ],
                timeout_seconds=max(120, (end_ms - start_ms) / 1000 * 4),
            )
            if await sha256_file(model_path.resolve()) != expected_model_checksum:
                raise WorkflowUserActionRequiredError(
                    "The MediaPipe face detector changed while framing was running"
                )
            value = json.loads(result.stdout)
            if not isinstance(value, dict) or value.get("mode") not in {
                "center_crop",
                "single_face_tracking",
            }:
                raise ValueError("invalid framing result")
            return {
                "schemaVersion": FRAMING_ARTIFACT_SCHEMA_VERSION,
                "scenesMs": scenes,
                **value,
            }
        except (MediaCommandError, json.JSONDecodeError, ValueError) as error:
            return {
                "schemaVersion": FRAMING_ARTIFACT_SCHEMA_VERSION,
                "requestedMode": requested,
                "mode": "center_crop",
                "fallbackReason": f"face_tracking_unavailable:{type(error).__name__}",
                "scenesMs": scenes,
                "samples": [],
            }
        finally:
            proxy_path.unlink(missing_ok=True)

    def _resolve_source(self, relative_path: str) -> Path:
        candidate = (self._source_root / relative_path).resolve(strict=True)
        if not candidate.is_relative_to(self._source_root) or not candidate.is_file():
            raise SourceValidationError("The registered source path is outside SOURCE_ROOT")
        return candidate

    async def _validate_source(
        self,
        path: Path,
        candidate: Mapping[str, Any],
    ) -> os.stat_result:
        stat = stat_file(path)
        expected_size = int(candidate["file_size_bytes"])
        expected_hash = str(candidate["content_hash"])
        if stat.st_size != expected_size:
            raise SourceValidationError("The source size changed after registration")
        cached = self._validated_sources.get(path)
        identity = (stat.st_size, stat.st_mtime_ns, expected_hash)
        if cached != identity:
            observed_hash = await sha256_file(path)
            final_stat = stat_file(path)
            if final_stat.st_size != stat.st_size or final_stat.st_mtime_ns != stat.st_mtime_ns:
                raise SourceValidationError("The source changed while it was being validated")
            if observed_hash != expected_hash:
                raise SourceValidationError("The source content changed after registration")
            self._validated_sources[path] = identity
            stat = final_stat
        return stat


def build_ass_captions(
    words: Sequence[Mapping[str, Any]],
    *,
    clip_start_ms: int,
) -> str:
    return build_ass_from_cues(caption_cues(words), clip_start_ms=clip_start_ms)


def build_ass_from_cues(
    cues: Sequence[Mapping[str, Any]], *, clip_start_ms: int, wrap: bool = False
) -> str:
    style_format = (
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,"
        "BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,"
        "BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding\n"
    )
    style = (
        "Style: LowerThird,Arial,62,&H00FFFFFF,&H00FFFFFF,&H00141414,&H80000000,"
        "-1,0,0,0,100,100,0,0,1,4,1,2,90,90,250,1\n"
    )
    header = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\n"
        f"WrapStyle: {0 if wrap else 2}\nScaledBorderAndShadow: yes\n\n[V4+ Styles]\n"
        + style_format
        + style
        + "\n[Events]\n"
        "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n"
    )
    events = [_caption_event([cue], clip_start_ms) for cue in cues]
    return header + "\n".join(events) + ("\n" if events else "")


def caption_cues(words: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    cues: list[dict[str, Any]] = []
    group: list[Mapping[str, Any]] = []
    for word in words:
        if group and (
            len(group) >= 6
            or int(word["endMs"]) - int(group[0]["startMs"]) > 2_500
            or _ends_sentence(str(group[-1].get("text", "")))
        ):
            cues.append(
                {
                    "startMs": int(group[0]["startMs"]),
                    "endMs": int(group[-1]["endMs"]),
                    "text": " ".join(str(word.get("text", "")).strip() for word in group),
                }
            )
            group = []
        group.append(word)
    if group:
        cues.append(
            {
                "startMs": int(group[0]["startMs"]),
                "endMs": int(group[-1]["endMs"]),
                "text": " ".join(str(word.get("text", "")).strip() for word in group),
            }
        )
    return cues


def build_video_filter(
    framing: Mapping[str, Any],
    caption_path: Path,
    *,
    width: int,
    height: int,
    video_start_delay_ms: int = 0,
    flip_intervals_ms: list[list[int]] | None = None,
    visual_effects: Mapping[str, Any] | None = None,
    branding: Mapping[str, Any] | None = None,
    branding_path: Path | None = None,
    icon_path: Path | None = None,
) -> str:
    if branding and (branding["titleBannerEnabled"] or branding["cherbiWatermarkEnabled"]):
        validate_branding(branding)
        if branding_path is None:
            raise SourceValidationError("The reviewed branding captions are missing")
        header_height = (
            round(height * HEADER_HEIGHT / 1920 / 2) * 2 if branding["titleBannerEnabled"] else 0
        )
        # Reserve header space before framing. Subtitles stay inside the footage;
        # the source remains undistorted and the full output is still 9:16.
        base = build_video_filter(
            framing,
            caption_path,
            width=width,
            height=height - header_height,
            video_start_delay_ms=video_start_delay_ms,
            flip_intervals_ms=flip_intervals_ms,
            visual_effects=visual_effects,
        )
        return branding_filter(base, branding, branding_path, icon_path, width=width, height=height)
    effects_filter = flip_filter(flip_intervals_ms or [])
    timestamp_filter = f"setpts=PTS-STARTPTS+{video_start_delay_ms / 1000:.3f}/TB,"
    # Input seeking retains the fraction between the requested start and the
    # first decoded frame. Use that time for shot decisions so overlapping
    # clips flip the same source frame, then retain the existing caption clock.
    initial_timestamp_filter = "" if effects_filter else timestamp_filter
    if effects_filter:
        effects_filter += timestamp_filter
    effects_filter += visual_filter(visual_effects or {})
    center_expression = "(iw-ow)/2"
    samples = framing.get("samples")
    if framing.get("mode") == "single_face_tracking" and isinstance(samples, list):
        valid = [sample for sample in samples if isinstance(sample, Mapping)]
        if valid:
            center_expression = _tracking_expression(valid)
    aspect = width / height
    escaped_caption_path = caption_path.resolve().as_posix().replace(":", "\\:").replace("'", "\\'")
    crop_scale = _center_crop_scale(framing)
    if framing.get("mode") == "fit_blur" or (
        framing.get("mode") == "center_crop" and crop_scale < 1
    ):
        if framing.get("mode") == "fit_blur":
            foreground = (
                f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2"
            )
        else:
            # Zoom out relative to a canvas-filling crop, then crop only the overflow.
            # Remaining space is supplied by the blurred background, without stretching.
            scaled_width = max(2, round(width * crop_scale / 2) * 2)
            scaled_height = max(2, round(height * crop_scale / 2) * 2)
            foreground = (
                f"scale={scaled_width}:{scaled_height}:force_original_aspect_ratio=increase:"
                "force_divisible_by=2,"
                f"crop=w='min(iw,{width})':h='min(ih,{height})'"
            )
        # Normalize non-square pixels before compositing either foreground treatment.
        return (
            f"{initial_timestamp_filter}"
            "scale=w='max(2,2*trunc(iw*sar/2))':h=ih,setsar=1,split=2[bg][fg];"
            f"[bg]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},gblur=sigma={width / 36:.3f}[blurred];"
            f"[fg]{foreground}[contained];"
            "[blurred][contained]overlay=(W-w)/2:(H-h)/2:shortest=1,"
            f"setsar=1,{effects_filter}ass=filename='{escaped_caption_path}'"
        )
    return (
        f"{initial_timestamp_filter}"
        f"scale=w='if(gt(a,{aspect}),-2,{width})':"
        f"h='if(gt(a,{aspect}),{height},-2)',"
        f"crop={width}:{height}:x='{center_expression}':y='(ih-oh)/2',"
        f"{effects_filter}ass=filename='{escaped_caption_path}'"
    )


def _center_crop_scale(value: Mapping[str, Any]) -> float:
    scale = value.get("centerCropScale", 1.0)
    if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not 0 < scale <= 1:
        raise SourceValidationError(
            "The center crop scale must be greater than zero and at most one"
        )
    return float(scale)


def _tracking_expression(samples: Sequence[Mapping[str, Any]]) -> str:
    sample_stride = max(1, len(samples) // 90)
    retained_samples = list(samples[::sample_stride])
    if retained_samples[-1] is not samples[-1]:
        retained_samples.append(samples[-1])
    points = [
        (
            max(0.0, float(sample.get("timeMs", 0)) / 1000),
            min(1.0, max(0.0, float(sample.get("centerX", 0.5)))),
        )
        for sample in retained_samples
    ]
    # Select the most recent sampled position. The worker has already applied smoothing,
    # dead zones, speed limits, and scene resets.
    expression = f"max(0,min(iw-ow,{points[0][1]}*iw-ow/2))"
    for time_value, center_x in points[1:]:
        position = f"max(0,min(iw-ow,{center_x}*iw-ow/2))"
        expression = f"if(gte(t,{time_value:.3f}),{position},{expression})"
    return expression


def _render_configuration(value: object) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise SourceValidationError("The candidate render configuration is missing")
    required = {"framingMode", "sceneThreshold", "faceSampleIntervalMs", "preview", "final"}
    if not required.issubset(value):
        raise SourceValidationError("The candidate render configuration is incomplete")
    result = dict(value)
    if result["framingMode"] not in {"center_crop", "single_face_tracking", "fit_blur"}:
        raise SourceValidationError("The candidate framing mode is invalid")
    _center_crop_scale(result)
    if "effectsPolicyVersion" in result:
        if result["effectsPolicyVersion"] not in {1, 2}:
            raise SourceValidationError("The candidate effects policy is unsupported")
        try:
            validate_effect_settings(result)
            if result["effectsPolicyVersion"] == 2:
                validate_visual_settings(result)
        except ValueError as error:
            raise SourceValidationError(str(error)) from error
    if "brandingPolicyVersion" in result:
        if result["brandingPolicyVersion"] != 1:
            raise SourceValidationError("The candidate branding policy is unsupported")
        result.update(branding_settings(result))
    for profile_name in ("preview", "final"):
        profile = result[profile_name]
        if not isinstance(profile, Mapping):
            raise SourceValidationError("A candidate render profile is invalid")
        try:
            width = int(profile["width"])
            height = int(profile["height"])
            crf = int(profile["crf"])
        except (KeyError, TypeError, ValueError) as error:
            raise SourceValidationError("A candidate render profile is invalid") from error
        if width <= 0 or height <= 0 or width / height != 9 / 16 or not 0 <= crf <= 51:
            raise SourceValidationError("A candidate render profile is invalid")
    return result


def validate_rendered_media(
    payload: object,
    *,
    expected_width: int,
    expected_height: int,
    expected_duration_ms: int,
) -> dict[str, object]:
    if not isinstance(payload, Mapping):
        raise SourceValidationError("The rendered-media probe is invalid")
    streams_value = payload.get("streams")
    if not isinstance(streams_value, list):
        raise SourceValidationError("The rendered media has no streams")
    streams = [stream for stream in streams_value if isinstance(stream, Mapping)]
    video_streams = [
        stream
        for stream in streams
        if stream.get("codec_type") == "video"
        and not (
            isinstance(stream.get("disposition"), Mapping)
            and stream["disposition"].get("attached_pic") == 1
        )
    ]
    audio_streams = [stream for stream in streams if stream.get("codec_type") == "audio"]
    if len(video_streams) != 1 or len(audio_streams) != 1:
        raise SourceValidationError(
            "The rendered media must contain exactly one video and one audio stream"
        )
    video = video_streams[0]
    audio = audio_streams[0]
    try:
        width = int(video["width"])
        height = int(video["height"])
    except (KeyError, TypeError, ValueError) as error:
        raise SourceValidationError("The rendered video dimensions are invalid") from error
    if width != expected_width or height != expected_height:
        raise SourceValidationError("The rendered video dimensions do not match the profile")
    if video.get("codec_name") != "h264" or audio.get("codec_name") != "aac":
        raise SourceValidationError("The rendered media codecs do not match the profile")
    stream_tolerance_ms = max(100, min(250, expected_duration_ms // 100))
    stream_durations: dict[str, int] = {}
    for stream, stream_name in ((video, "video"), (audio, "audio")):
        packet_count_value = stream.get("nb_read_packets")
        if packet_count_value is None:
            raise SourceValidationError(f"The rendered {stream_name} packet count is missing")
        try:
            packet_count = int(packet_count_value)
        except (TypeError, ValueError) as error:
            raise SourceValidationError(
                f"The rendered {stream_name} packet count is invalid"
            ) from error
        if packet_count <= 0:
            raise SourceValidationError(f"The rendered {stream_name} stream is empty")
        stream_start_ms, stream_end_ms = _rendered_stream_timeline_ms(stream, stream_name)
        if (
            abs(stream_start_ms) > stream_tolerance_ms
            or abs(stream_end_ms - expected_duration_ms) > stream_tolerance_ms
        ):
            raise SourceValidationError(
                f"The rendered {stream_name} stream does not cover the candidate timeline"
            )
        stream_durations[stream_name] = stream_end_ms - stream_start_ms
    format_value = payload.get("format")
    if not isinstance(format_value, Mapping):
        raise SourceValidationError("The rendered-media duration is missing")
    try:
        duration_seconds = float(str(format_value["duration"]))
        if not math.isfinite(duration_seconds):
            raise ValueError("non-finite duration")
        duration_ms = round(duration_seconds * 1000)
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        raise SourceValidationError("The rendered-media duration is invalid") from error
    tolerance_ms = max(100, min(1_000, expected_duration_ms // 20))
    if duration_ms <= 0 or abs(duration_ms - expected_duration_ms) > tolerance_ms:
        raise SourceValidationError(
            "The rendered-media duration does not match the candidate "
            f"(expected {expected_duration_ms} ms, container {duration_ms} ms, "
            f"video {stream_durations['video']} ms, audio {stream_durations['audio']} ms)"
        )
    return {
        "width": width,
        "height": height,
        "codec": str(video["codec_name"]),
        "audioCodec": str(audio["codec_name"]),
        "durationMs": duration_ms,
        "videoDurationMs": stream_durations["video"],
        "audioDurationMs": stream_durations["audio"],
        **(
            {"audioChannels": int(audio["channels"]), "audioSampleRate": int(audio["sample_rate"])}
            if audio.get("channels") is not None and audio.get("sample_rate") is not None
            else {}
        ),
    }


def _rendered_stream_timeline_ms(
    stream: Mapping[str, Any],
    stream_name: str,
) -> tuple[int, int]:
    try:
        start_seconds = float(str(stream["start_time"]))
        duration_value = stream.get("duration")
        if duration_value is not None and str(duration_value) != "N/A":
            duration_seconds = float(str(duration_value))
        else:
            duration_seconds = int(str(stream["duration_ts"])) * float(
                Fraction(str(stream["time_base"]))
            )
    except (KeyError, TypeError, ValueError, ZeroDivisionError, OverflowError) as error:
        raise SourceValidationError(f"The rendered {stream_name} timeline is invalid") from error
    if (
        not math.isfinite(start_seconds)
        or not math.isfinite(duration_seconds)
        or duration_seconds <= 0
    ):
        raise SourceValidationError(f"The rendered {stream_name} timeline is invalid")
    try:
        start_ms = round(start_seconds * 1000)
        duration_ms = round(duration_seconds * 1000)
    except OverflowError as error:
        raise SourceValidationError(f"The rendered {stream_name} timeline is invalid") from error
    return start_ms, start_ms + duration_ms


def _video_timeline_offset_ms(technical: Mapping[str, Any]) -> int:
    video = technical.get("video")
    if not isinstance(video, Mapping):
        raise SourceValidationError("The primary video timing metadata is missing")
    try:
        timeline_origin_ms = int(technical.get("timelineOriginMs", 0))
        start_value = video.get("startTimeMs")
        video_start_ms = timeline_origin_ms if start_value is None else int(start_value)
    except (TypeError, ValueError) as error:
        raise SourceValidationError("The primary video timing metadata is invalid") from error
    return video_start_ms - timeline_origin_ms


def _render_audio_stream_index(
    configuration: object,
    technical: Mapping[str, Any],
) -> int:
    values = configuration if isinstance(configuration, Mapping) else {}
    transcription_value = values.get("transcription")
    transcription = transcription_value if isinstance(transcription_value, Mapping) else {}
    selected_value = transcription.get(
        "audioStreamIndex",
        technical.get("primaryAudioStreamIndex"),
    )
    if selected_value is None:
        selected_value = technical.get("primaryAudioStreamIndex")
    try:
        selected = int(selected_value)
    except (TypeError, ValueError) as error:
        raise SourceValidationError("The selected render audio stream is invalid") from error
    audio = technical.get("audio")
    if not isinstance(audio, list) or not any(
        isinstance(stream, Mapping) and stream.get("index") == selected for stream in audio
    ):
        raise SourceValidationError("The selected render audio stream is unavailable")
    return selected


def _load_transcript(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise SourceValidationError("The transcript artifact is invalid") from error
    if not isinstance(value, dict) or not isinstance(value.get("words"), list):
        raise SourceValidationError("The transcript artifact is invalid")
    return value


def _load_json_artifact(path: Path, name: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise SourceValidationError(f"The reviewed {name} is invalid") from error
    if not isinstance(value, dict):
        raise SourceValidationError(f"The reviewed {name} is invalid")
    return value


def _caption_event(words: Sequence[Mapping[str, Any]], clip_start_ms: int) -> str:
    start = max(0, int(words[0]["startMs"]) - clip_start_ms)
    end = max(start + 100, int(words[-1]["endMs"]) - clip_start_ms)
    text = " ".join(str(word.get("text", "")).strip() for word in words)
    text = text.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}")
    return f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},LowerThird,,0,0,0,,{text}"


def _ass_time(milliseconds: int) -> str:
    centiseconds = max(0, milliseconds) // 10
    hours, remainder = divmod(centiseconds, 360_000)
    minutes, remainder = divmod(remainder, 6_000)
    seconds, fraction = divmod(remainder, 100)
    return f"{hours}:{minutes:02d}:{seconds:02d}.{fraction:02d}"


def _ends_sentence(text: str) -> bool:
    return bool(re.search(r"[.!?][\"')\]]?$", text.strip()))


def _seconds(milliseconds: int) -> str:
    return f"{milliseconds / 1000:.3f}"
