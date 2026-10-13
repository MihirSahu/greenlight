from __future__ import annotations

import hashlib
import json
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from .artifact_store import ArtifactStore
from .config import Settings
from .graph.state import WorkflowState
from .media_process import run_media_command
from .openai_transcription import (
    CHUNK_PADDING_SECONDS,
    CHUNK_SECONDS,
    OPENAI_TRANSCRIPT_CONTRACT_VERSION,
    OPENAI_WHISPER_REQUEST_VERSION,
    OpenAIWhisperTranscriber,
)
from .repository import RepositoryUnavailableError, WorkflowRepository
from .transcript_contract import (
    ANALYSIS_AUDIO_CONTRACT_VERSION,
    TRANSCRIPT_ARTIFACT_SCHEMA_VERSION,
    TRANSCRIPT_PROCESSOR_CONTRACT_VERSION,
)

MEDIA_EXTENSIONS = frozenset(
    {
        ".avi",
        ".m4v",
        ".mkv",
        ".mov",
        ".mp4",
        ".mpeg",
        ".mpg",
        ".webm",
        ".wmv",
    }
)
SOURCE_MANIFEST_SCHEMA_VERSION = 2
PROBE_PROCESSOR_CONTRACT_VERSION = 2


class SourceValidationError(RuntimeError):
    pass


@dataclass(frozen=True)
class ScanSummary:
    scanned: int
    registered: int
    existing: int
    skipped: int
    errors: tuple[str, ...]
    removed: int = 0

    def as_dict(self) -> dict[str, object]:
        return {
            "scanned": self.scanned,
            "registered": self.registered,
            "existing": self.existing,
            "skipped": self.skipped,
            "errors": list(self.errors),
            "removed": self.removed,
        }


@dataclass(frozen=True)
class AnalysisAudioSelection:
    stream_index: int
    timeline_offset_ms: int


class SourceScanner:
    def __init__(self, settings: Settings, repository: WorkflowRepository) -> None:
        self._source_root = settings.source_root.resolve()
        self._repository = repository

    async def scan(self) -> ScanSummary:
        if not self._source_root.exists():
            raise SourceValidationError(f"Source root does not exist: {self._source_root}")
        if not self._source_root.is_dir():
            raise SourceValidationError(f"Source root is not a directory: {self._source_root}")

        paths = await discover_media_files(self._source_root)
        registered = 0
        existing = 0
        skipped = 0
        errors: list[str] = []
        discovered_hashes: set[str] = set()
        for path in paths:
            relative_display = path.relative_to(self._source_root).as_posix()
            try:
                resolved = path.resolve(strict=True)
                if not resolved.is_relative_to(self._source_root):
                    skipped += 1
                    errors.append(f"{relative_display}: resolves outside SOURCE_ROOT")
                    continue
                stat = resolved.stat()
                if stat.st_size <= 0:
                    skipped += 1
                    errors.append(f"{relative_display}: empty files are ignored")
                    continue
                content_hash = await sha256_file(resolved)
                final_stat = resolved.stat()
                if final_stat.st_size != stat.st_size or final_stat.st_mtime_ns != stat.st_mtime_ns:
                    raise SourceValidationError("file changed while it was being hashed")
                was_registered = await self._repository.register_discovered_source(
                    content_hash=content_hash,
                    original_path=relative_display,
                    file_size_bytes=stat.st_size,
                    modified_at=datetime.fromtimestamp(final_stat.st_mtime, tz=UTC),
                )
                discovered_hashes.add(content_hash)
                if was_registered:
                    registered += 1
                else:
                    existing += 1
            except RepositoryUnavailableError:
                raise
            except (OSError, RuntimeError) as error:
                skipped += 1
                errors.append(f"{relative_display}: {error}")
        # Never hide sources on an incomplete scan: unreadable/changing files may
        # still belong to the catalog. A later successful scan can reconcile them.
        removed = 0
        if not errors:
            removed = await self._repository.reconcile_source_files(sorted(discovered_hashes))
        return ScanSummary(
            scanned=len(paths),
            registered=registered,
            existing=existing,
            skipped=skipped,
            errors=tuple(errors),
            removed=removed,
        )


class IngestionService:
    def __init__(self, settings: Settings, repository: WorkflowRepository) -> None:
        self._settings = settings
        self._repository = repository
        self._source_root = settings.source_root.resolve()
        self._work_root = settings.work_root.resolve()

    async def probe(self, state: WorkflowState, execution_fence: int) -> WorkflowState:
        run_id = UUID(state["workflow_run_id"])
        source_id = UUID(state["source_id"])
        inputs = await self._repository.get_ingestion_inputs(
            run_id,
            source_id,
            execution_fence,
        )
        source_path = self._resolve_source(str(inputs["original_path"]))
        stat = await self._validate_source_identity(source_path, inputs)

        result = await run_media_command(
            [
                self._settings.ffprobe_path,
                "-v",
                "error",
                "-show_format",
                "-show_streams",
                "-of",
                "json",
                str(source_path),
            ],
            timeout_seconds=120,
        )
        try:
            raw_metadata = json.loads(result.stdout)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise SourceValidationError("ffprobe returned invalid JSON") from error
        probed_source_stat = stat_file(source_path)
        if (
            probed_source_stat.st_size != stat.st_size
            or probed_source_stat.st_mtime_ns != stat.st_mtime_ns
        ):
            raise SourceValidationError("The source changed while it was being probed")
        technical_metadata = normalize_probe_metadata(raw_metadata)
        duration_ms = int(str(technical_metadata["durationMs"]))

        manifest = {
            "schemaVersion": SOURCE_MANIFEST_SCHEMA_VERSION,
            "sourceId": str(source_id),
            "relativePath": str(inputs["original_path"]),
            "contentHash": str(inputs["content_hash"]),
            "fileSizeBytes": stat.st_size,
            "technicalMetadata": technical_metadata,
        }
        manifest_bytes = canonical_json(manifest)
        manifest_checksum = sha256_bytes(manifest_bytes)
        probe_configuration_hash = configuration_hash(
            {"processorContractVersion": PROBE_PROCESSOR_CONTRACT_VERSION}
        )
        manifest_path = content_addressed_artifact_path(
            self._work_root / "sources" / str(source_id) / "probe" / probe_configuration_hash,
            manifest_checksum,
            ".json",
        )
        self._atomic_write_artifact(manifest_path, manifest_bytes)
        await self._repository.persist_probe(
            run_id=run_id,
            source_id=source_id,
            execution_fence=execution_fence,
            technical_metadata=technical_metadata,
            artifact_path=self._artifact_path(manifest_path),
            checksum=manifest_checksum,
            configuration_hash=probe_configuration_hash,
        )
        return {
            "source_duration_ms": duration_ms,
            "source_technical_metadata": technical_metadata,
        }

    async def transcribe(self, state: WorkflowState, execution_fence: int) -> WorkflowState:
        run_id = UUID(state["workflow_run_id"])
        source_id = UUID(state["source_id"])
        inputs = await self._repository.get_ingestion_inputs(
            run_id,
            source_id,
            execution_fence,
        )
        source_path = self._resolve_source(str(inputs["original_path"]))
        source_stat = await self._validate_source_identity(source_path, inputs)
        transcription_config = self._transcription_config(inputs["configuration"])
        provider = str(transcription_config["provider"])
        audio_selection = select_analysis_audio_stream(
            state.get("source_technical_metadata", inputs.get("technical_metadata")),
            transcription_config.get("audioStreamIndex"),
        )
        audio_config = analysis_audio_configuration(audio_selection)
        audio_hash = configuration_hash(audio_config)
        transcript_hash = transcript_configuration_hash(transcription_config, audio_hash)

        source_work = self._work_root / "sources" / str(source_id)
        cached = await self._repository.find_cached_transcript(source_id, transcript_hash)
        if cached is not None:
            cached_path = self._resolve_artifact(str(cached["artifact_path"]))
            cached_checksum = (
                await sha256_file(cached_path)
                if cached_path.is_relative_to(source_work) and cached_path.is_file()
                else None
            )
            if cached_checksum == cached["checksum"]:
                transcript_id = await self._repository.persist_transcript(
                    run_id=run_id,
                    source_id=source_id,
                    execution_fence=execution_fence,
                    provider=provider,
                    model=str(cached["model"]),
                    configuration_hash=transcript_hash,
                    language=cached["language"],
                    duration_ms=int(cached["duration_ms"]),
                    artifact_path=str(cached["artifact_path"]),
                    checksum=str(cached["checksum"]),
                    word_count=int(cached["word_count"]),
                    cached=True,
                )
                return {"transcript_id": str(transcript_id), "transcript_chunk_count": 0}

        audio_root = source_work / "audio" / audio_hash
        cached_audio = await self._repository.find_cached_artifact(
            source_id,
            "analysis_audio",
            audio_hash,
        )
        audio_path: Path | None = None
        audio_checksum: str | None = None
        audio_cached = False
        if cached_audio is not None:
            cached_audio_path = self._resolve_artifact(str(cached_audio["path"]))
            if cached_audio_path.is_relative_to(source_work) and cached_audio_path.is_file():
                observed_audio_checksum = await sha256_file(cached_audio_path)
                if observed_audio_checksum == cached_audio["checksum"]:
                    audio_path = cached_audio_path
                    audio_checksum = observed_audio_checksum
                    audio_cached = True
        if audio_path is None:
            temporary_audio = audio_root / f".{run_id}.{uuid4().hex}.tmp"
            temporary_audio = self._prepare_artifact_path(temporary_audio)
            try:
                await run_media_command(
                    [
                        self._settings.ffmpeg_path,
                        "-nostdin",
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-i",
                        str(source_path),
                        "-map",
                        f"0:{audio_selection.stream_index}",
                        "-vn",
                        "-ac",
                        "1",
                        "-ar",
                        "16000",
                        "-c:a",
                        "pcm_s16le",
                        "-f",
                        "wav",
                        "-y",
                        str(temporary_audio),
                    ]
                )
                final_source_stat = stat_file(source_path)
                if (
                    final_source_stat.st_size != source_stat.st_size
                    or final_source_stat.st_mtime_ns != source_stat.st_mtime_ns
                ):
                    raise SourceValidationError(
                        "The source changed while analysis audio was being prepared"
                    )
                audio_checksum = await sha256_file(temporary_audio)
                audio_path = content_addressed_artifact_path(
                    audio_root,
                    audio_checksum,
                    ".wav",
                )
                audio_path = self._prepare_artifact_path(audio_path)
                os.replace(temporary_audio, audio_path)
            finally:
                temporary_audio.unlink(missing_ok=True)
        assert audio_path is not None
        assert audio_checksum is not None
        await self._repository.persist_analysis_audio(
            run_id=run_id,
            source_id=source_id,
            execution_fence=execution_fence,
            artifact_path=self._artifact_path(audio_path),
            checksum=audio_checksum,
            configuration_hash=audio_hash,
            stream_index=audio_selection.stream_index,
            timeline_offset_ms=audio_selection.timeline_offset_ms,
            cached=audio_cached,
        )

        transcript_root = source_work / "transcript" / transcript_hash
        temporary_transcript = transcript_root / f".{run_id}.{uuid4().hex}.tmp"
        temporary_transcript = self._prepare_artifact_path(temporary_transcript)
        try:
            transcript_summary = await self._create_transcript(
                audio_path,
                temporary_transcript,
                transcription_config,
                audio_checksum=audio_checksum,
                timeline_offset_ms=audio_selection.timeline_offset_ms,
                # Keep raw responses in their original namespace when assembly changes.
                openai_cache_root=source_work
                / "transcript"
                / transcript_configuration_hash(
                    transcription_config,
                    audio_hash,
                    openai_contract_version=OPENAI_WHISPER_REQUEST_VERSION,
                )
                / "openai",
            )
            validate_transcript_summary(
                transcript_summary,
                expected_timeline_offset_ms=audio_selection.timeline_offset_ms,
            )
            if not temporary_transcript.is_file() or stat_file(temporary_transcript).st_size <= 0:
                raise SourceValidationError("The transcription worker did not create an artifact")
            transcript_checksum = await sha256_file(temporary_transcript)
            if transcript_checksum != transcript_summary["checksum"]:
                raise SourceValidationError("The transcript artifact checksum does not match")
            transcript_path = content_addressed_artifact_path(
                transcript_root,
                transcript_checksum,
                ".json",
            )
            transcript_path = self._prepare_artifact_path(transcript_path)
            os.replace(temporary_transcript, transcript_path)
        finally:
            temporary_transcript.unlink(missing_ok=True)

        if await sha256_file(transcript_path) != transcript_checksum:
            raise SourceValidationError("The transcript artifact checksum does not match")

        transcript_id = await self._repository.persist_transcript(
            run_id=run_id,
            source_id=source_id,
            execution_fence=execution_fence,
            provider=provider,
            model=str(transcription_config["model"]),
            configuration_hash=transcript_hash,
            language=str(transcript_summary["language"]),
            duration_ms=int(transcript_summary["durationMs"]),
            artifact_path=self._artifact_path(transcript_path),
            checksum=transcript_checksum,
            word_count=int(transcript_summary["wordCount"]),
            cached=False,
        )
        return {"transcript_id": str(transcript_id), "transcript_chunk_count": 0}

    async def _create_transcript(
        self,
        audio_path: Path,
        output_path: Path,
        configuration: Mapping[str, object],
        *,
        audio_checksum: str,
        timeline_offset_ms: int,
        openai_cache_root: Path,
    ) -> Any:
        language = configuration["language"]
        if configuration["provider"] == "openai":
            transcriber = OpenAIWhisperTranscriber(
                self._settings.openai_api_key.get_secret_value(), ArtifactStore(self._work_root)
            )
            payload = await transcriber.transcribe(
                audio_path,
                openai_cache_root,
                audio_checksum=audio_checksum,
                language=str(language) if language is not None else None,
                timeline_offset_ms=timeline_offset_ms,
            )
            content = canonical_json(payload)
            self._atomic_write_artifact(output_path, content)
            return {
                "language": payload["language"],
                "durationMs": payload["durationMs"],
                "wordCount": len(payload["words"]),
                "timelineOffsetMs": timeline_offset_ms,
                "checksum": sha256_bytes(content),
            }
        worker_arguments = [
            sys.executable,
            "-m",
            "greenlight_workflow.transcribe_worker",
            "--audio",
            str(audio_path),
            "--output",
            str(output_path),
            "--model",
            str(configuration["model"]),
            "--device",
            str(configuration["device"]),
            "--compute-type",
            str(configuration["computeType"]),
            "--beam-size",
            str(configuration["beamSize"]),
            "--timeline-offset-ms",
            str(timeline_offset_ms),
        ]
        if language is not None:
            worker_arguments.extend(["--language", str(language)])
        worker_result = await run_media_command(worker_arguments)
        try:
            return json.loads(worker_result.stdout)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise SourceValidationError(
                "The transcription worker returned invalid summary JSON"
            ) from error

    def _resolve_source(self, relative_path: str) -> Path:
        candidate = (self._source_root / relative_path).resolve(strict=True)
        if not candidate.is_relative_to(self._source_root) or not candidate.is_file():
            raise SourceValidationError("The registered source path is outside SOURCE_ROOT")
        return candidate

    def _resolve_artifact(self, relative_path: str) -> Path:
        candidate = (self._work_root / relative_path).resolve(strict=False)
        if not candidate.is_relative_to(self._work_root):
            raise SourceValidationError("A cached artifact path is outside WORK_ROOT")
        return candidate

    def _artifact_path(self, path: Path) -> str:
        resolved = path.resolve(strict=False)
        if not resolved.is_relative_to(self._work_root):
            raise SourceValidationError("An artifact path is outside WORK_ROOT")
        return resolved.relative_to(self._work_root).as_posix()

    def _prepare_artifact_path(self, path: Path) -> Path:
        """Create and validate artifact parents before an external writer uses them."""

        self._work_root.mkdir(parents=True, exist_ok=True)
        lexical_path = Path(os.path.abspath(path))
        if not lexical_path.is_relative_to(self._work_root):
            raise SourceValidationError("Artifact path is outside WORK_ROOT")

        current = self._work_root
        for component in lexical_path.parent.relative_to(self._work_root).parts:
            current /= component
            if current.is_symlink():
                raise SourceValidationError("Artifact parent cannot be a symbolic link")
            current.mkdir(exist_ok=True)
            resolved_parent = current.resolve(strict=True)
            if not resolved_parent.is_relative_to(self._work_root):
                raise SourceValidationError("Artifact parent resolves outside WORK_ROOT")

        if lexical_path.is_symlink():
            raise SourceValidationError("Artifact path cannot be a symbolic link")
        if not lexical_path.resolve(strict=False).is_relative_to(self._work_root):
            raise SourceValidationError("Artifact path resolves outside WORK_ROOT")
        return lexical_path

    def _atomic_write_artifact(self, path: Path, content: bytes) -> None:
        path = self._prepare_artifact_path(path)
        temporary = self._prepare_artifact_path(path.with_name(f".{path.name}.{uuid4().hex}.tmp"))
        try:
            temporary.write_bytes(content)
            path = self._prepare_artifact_path(path)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    async def _validate_source_identity(
        self,
        source_path: Path,
        inputs: Mapping[str, object],
    ) -> os.stat_result:
        stat = stat_file(source_path)
        try:
            expected_size = int(str(inputs["file_size_bytes"]))
            expected_hash = str(inputs["content_hash"])
        except (KeyError, TypeError, ValueError) as error:
            raise SourceValidationError("The registered source identity is incomplete") from error
        if stat.st_size != expected_size:
            raise SourceValidationError("The source size changed after it was registered")
        observed_hash = await sha256_file(source_path)
        final_stat = stat_file(source_path)
        if final_stat.st_size != stat.st_size or final_stat.st_mtime_ns != stat.st_mtime_ns:
            raise SourceValidationError("The source changed while it was being validated")
        if observed_hash != expected_hash:
            raise SourceValidationError("The source content changed after it was registered")
        return final_stat

    def _transcription_config(self, snapshot: object) -> dict[str, object]:
        values = snapshot if isinstance(snapshot, Mapping) else {}
        section = values.get("transcription")
        transcription = section if isinstance(section, Mapping) else {}
        provider = transcription.get("provider", "faster-whisper")
        if not isinstance(provider, str) or provider not in {"faster-whisper", "openai"}:
            raise SourceValidationError("The transcription provider is invalid")
        language = transcription.get("language")
        if isinstance(language, str):
            language = language.strip() or None
        raw_audio_stream_index = transcription.get("audioStreamIndex")
        audio_stream_index = _optional_int(raw_audio_stream_index)
        if raw_audio_stream_index is not None and (
            audio_stream_index is None or audio_stream_index < 0
        ):
            raise SourceValidationError("The configured audio stream index is invalid")
        if provider == "openai":
            if transcription.get("model", "whisper-1") != "whisper-1":
                raise SourceValidationError("OpenAI transcription requires the whisper-1 model")
            return {
                "provider": "openai",
                "model": "whisper-1",
                "language": language,
                "audioStreamIndex": audio_stream_index,
                "wordTimestamps": True,
                "chunkSeconds": CHUNK_SECONDS,
                "chunkPaddingSeconds": CHUNK_PADDING_SECONDS,
            }
        return {
            "provider": "faster-whisper",
            "model": transcription.get("model", "large-v3"),
            "language": language,
            "device": transcription.get("device", "auto"),
            "computeType": transcription.get("computeType", "default"),
            "beamSize": transcription.get("beamSize", 5),
            "audioStreamIndex": audio_stream_index,
            "wordTimestamps": True,
            "vadFilter": True,
        }


def normalize_probe_metadata(payload: object) -> dict[str, object]:
    if not isinstance(payload, Mapping):
        raise SourceValidationError("ffprobe output must be an object")
    streams_value = payload.get("streams")
    if not isinstance(streams_value, list):
        raise SourceValidationError("ffprobe did not return media streams")
    streams = [stream for stream in streams_value if isinstance(stream, Mapping)]
    video_streams = [
        stream
        for stream in streams
        if stream.get("codec_type") == "video" and not _stream_disposition(stream, "attached_pic")
    ]
    if not video_streams:
        raise SourceValidationError("The source does not contain a timeline video stream")
    audio_streams = [stream for stream in streams if stream.get("codec_type") == "audio"]
    if not audio_streams:
        raise SourceValidationError("The source does not contain an audio stream")
    format_value = payload.get("format")
    format_data = format_value if isinstance(format_value, Mapping) else {}
    primary_video = _select_default_stream(video_streams)
    primary_audio = _select_default_stream(audio_streams)
    primary_video_index = _required_stream_index(primary_video)
    primary_audio_index = _required_stream_index(primary_audio)
    timeline_origin_ms = _seconds_to_ms(format_data.get("start_time"))
    if timeline_origin_ms is None:
        start_times = [
            start
            for stream in (*video_streams, *audio_streams)
            if (start := _seconds_to_ms(stream.get("start_time"))) is not None
        ]
        timeline_origin_ms = min(start_times, default=0)
    durations = [_seconds_to_ms(format_data.get("duration"))]
    durations.extend(
        _stream_timeline_offset_ms(stream, timeline_origin_ms) + stream_duration
        for stream in (*video_streams, *audio_streams)
        if (stream_duration := _seconds_to_ms(stream.get("duration"))) is not None
    )
    duration_ms = max((duration for duration in durations if duration is not None), default=0)
    if duration_ms <= 0:
        raise SourceValidationError("The source duration could not be determined")
    primary_audio_start_ms = _seconds_to_ms(primary_audio.get("start_time"))
    if primary_audio_start_ms is None:
        primary_audio_start_ms = timeline_origin_ms
    analysis_timeline_offset_ms = primary_audio_start_ms - timeline_origin_ms
    return {
        "durationMs": duration_ms,
        "formatName": format_data.get("format_name"),
        "bitRate": _optional_int(format_data.get("bit_rate")),
        "timelineOriginMs": timeline_origin_ms,
        "primaryVideoStreamIndex": primary_video_index,
        "primaryAudioStreamIndex": primary_audio_index,
        "analysisTimelineOffsetMs": analysis_timeline_offset_ms,
        "video": {
            "index": primary_video_index,
            "codec": primary_video.get("codec_name"),
            "width": _optional_int(primary_video.get("width")),
            "height": _optional_int(primary_video.get("height")),
            "frameRate": primary_video.get("avg_frame_rate"),
            "pixelFormat": primary_video.get("pix_fmt"),
            "rotationDegrees": _rotation_degrees(primary_video),
            "startTimeMs": _seconds_to_ms(primary_video.get("start_time")),
            "default": _stream_disposition(primary_video, "default"),
        },
        "audio": [
            {
                "index": _required_stream_index(stream),
                "codec": stream.get("codec_name"),
                "sampleRate": _optional_int(stream.get("sample_rate")),
                "channels": _optional_int(stream.get("channels")),
                "startTimeMs": _seconds_to_ms(stream.get("start_time")),
                "timelineOffsetMs": _stream_timeline_offset_ms(stream, timeline_origin_ms),
                "default": _stream_disposition(stream, "default"),
                "language": _stream_language(stream),
            }
            for stream in audio_streams
        ],
        "streamCount": len(streams),
        "streams": [
            {
                "index": _optional_int(stream.get("index")),
                "type": stream.get("codec_type"),
                "codec": stream.get("codec_name"),
                "durationMs": _seconds_to_ms(stream.get("duration")),
                "startTimeMs": _seconds_to_ms(stream.get("start_time")),
                "default": _stream_disposition(stream, "default"),
                "attachedPicture": _stream_disposition(stream, "attached_pic"),
            }
            for stream in streams
        ],
    }


def select_analysis_audio_stream(
    technical_metadata: object,
    configured_stream_index: object,
) -> AnalysisAudioSelection:
    if not isinstance(technical_metadata, Mapping):
        raise SourceValidationError("The source must be probed before transcription")
    audio_value = technical_metadata.get("audio")
    if not isinstance(audio_value, list):
        raise SourceValidationError("Probe metadata does not contain audio streams")
    audio_streams = [stream for stream in audio_value if isinstance(stream, Mapping)]
    requested_index = _optional_int(configured_stream_index)
    if configured_stream_index is not None and requested_index is None:
        raise SourceValidationError("The configured audio stream index is invalid")
    if requested_index is None:
        requested_index = _optional_int(technical_metadata.get("primaryAudioStreamIndex"))
    selected = next(
        (
            stream
            for stream in audio_streams
            if _optional_int(stream.get("index")) == requested_index
        ),
        None,
    )
    if selected is None or requested_index is None:
        raise SourceValidationError("The configured audio stream is not available")
    timeline_offset_ms = _optional_int(selected.get("timelineOffsetMs"))
    if timeline_offset_ms is None:
        raise SourceValidationError("Probe metadata is missing the audio timeline offset")
    return AnalysisAudioSelection(requested_index, timeline_offset_ms)


def analysis_audio_configuration(
    selection: AnalysisAudioSelection,
) -> dict[str, object]:
    return {
        "contractVersion": ANALYSIS_AUDIO_CONTRACT_VERSION,
        "codec": "pcm_s16le",
        "sampleRate": 16000,
        "channels": 1,
        "streamIndex": selection.stream_index,
        "timelineOffsetMs": selection.timeline_offset_ms,
    }


def validate_transcript_summary(
    payload: object,
    expected_timeline_offset_ms: int | None = None,
) -> None:
    if not isinstance(payload, Mapping):
        raise SourceValidationError("The transcription worker summary must be an object")
    if not isinstance(payload.get("language"), str) or not payload["language"]:
        raise SourceValidationError("The transcript language is invalid")
    if not isinstance(payload.get("durationMs"), int) or payload["durationMs"] <= 0:
        raise SourceValidationError("The transcript duration is invalid")
    if not isinstance(payload.get("wordCount"), int) or payload["wordCount"] < 0:
        raise SourceValidationError("The transcript word count is invalid")
    if (
        expected_timeline_offset_ms is not None
        and payload.get("timelineOffsetMs") != expected_timeline_offset_ms
    ):
        raise SourceValidationError("The transcript timeline offset is invalid")
    checksum = payload.get("checksum")
    if not isinstance(checksum, str) or len(checksum) != 64:
        raise SourceValidationError("The transcript checksum is invalid")
    if any(character not in "0123456789abcdef" for character in checksum):
        raise SourceValidationError("The transcript checksum is invalid")


async def sha256_file(path: Path) -> str:
    result = await run_media_command(
        [sys.executable, "-m", "greenlight_workflow.file_worker", "hash", "--path", str(path)]
    )
    digest = result.stdout.decode("ascii", errors="strict").strip()
    if len(digest) != 64 or any(character not in "0123456789abcdef" for character in digest):
        raise SourceValidationError("The file hash worker returned an invalid digest")
    return digest


async def discover_media_files(source_root: Path) -> list[Path]:
    arguments = [
        sys.executable,
        "-m",
        "greenlight_workflow.file_worker",
        "discover",
        "--root",
        str(source_root),
    ]
    for extension in sorted(MEDIA_EXTENSIONS):
        arguments.extend(["--extension", extension])
    result = await run_media_command(arguments)
    try:
        values = json.loads(result.stdout)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise SourceValidationError("The source discovery worker returned invalid JSON") from error
    if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
        raise SourceValidationError("The source discovery worker returned invalid paths")
    return [source_root / value for value in values]


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def configuration_hash(value: Mapping[str, object]) -> str:
    return sha256_bytes(canonical_json(value))


def transcript_configuration_hash(
    transcription_config: Mapping[str, object],
    audio_configuration_hash: str,
    *,
    openai_contract_version: int = OPENAI_TRANSCRIPT_CONTRACT_VERSION,
) -> str:
    if transcription_config.get("provider") == "openai":
        return configuration_hash(
            {
                **transcription_config,
                "audioConfigurationHash": audio_configuration_hash,
                "artifactSchemaVersion": TRANSCRIPT_ARTIFACT_SCHEMA_VERSION,
                "processorContractVersion": openai_contract_version,
            }
        )
    # Preserve the identity of local transcripts created before provider selection.
    local_config = {key: value for key, value in transcription_config.items() if key != "provider"}
    try:
        faster_whisper_version = version("faster-whisper")
    except PackageNotFoundError:
        faster_whisper_version = "unavailable"
    return configuration_hash(
        {
            **local_config,
            "audioConfigurationHash": audio_configuration_hash,
            "artifactSchemaVersion": TRANSCRIPT_ARTIFACT_SCHEMA_VERSION,
            "processorContractVersion": TRANSCRIPT_PROCESSOR_CONTRACT_VERSION,
            "fasterWhisperVersion": faster_whisper_version,
        }
    )


def content_addressed_artifact_path(root: Path, checksum: str, suffix: str) -> Path:
    if len(checksum) != 64 or any(character not in "0123456789abcdef" for character in checksum):
        raise SourceValidationError("An artifact checksum is invalid")
    return root / f"{checksum}{suffix}"


def canonical_json(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def stat_file(path: Path) -> os.stat_result:
    """Read small filesystem metadata without moving bulk work onto the event loop."""

    return path.stat()


def _seconds_to_ms(value: object) -> int | None:
    try:
        return round(float(str(value)) * 1000)
    except (TypeError, ValueError):
        return None


def _optional_int(value: object) -> int | None:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return None


def _required_stream_index(stream: Mapping[object, object]) -> int:
    index = _optional_int(stream.get("index"))
    if index is None or index < 0:
        raise SourceValidationError("ffprobe returned a media stream without a valid index")
    return index


def _stream_disposition(stream: Mapping[object, object], name: str) -> bool:
    disposition = stream.get("disposition")
    if not isinstance(disposition, Mapping):
        return False
    return _optional_int(disposition.get(name)) == 1


def _select_default_stream(
    streams: list[Mapping[object, object]],
) -> Mapping[object, object]:
    return min(
        streams,
        key=lambda stream: (
            not _stream_disposition(stream, "default"),
            _required_stream_index(stream),
        ),
    )


def _stream_timeline_offset_ms(
    stream: Mapping[object, object],
    timeline_origin_ms: int,
) -> int:
    stream_start_ms = _seconds_to_ms(stream.get("start_time"))
    return (timeline_origin_ms if stream_start_ms is None else stream_start_ms) - timeline_origin_ms


def _stream_language(stream: Mapping[object, object]) -> str | None:
    tags = stream.get("tags")
    if not isinstance(tags, Mapping):
        return None
    language = tags.get("language")
    return language if isinstance(language, str) and language else None


def _rotation_degrees(stream: Mapping[object, object]) -> int:
    side_data = stream.get("side_data_list")
    if isinstance(side_data, list):
        for item in side_data:
            if isinstance(item, Mapping):
                rotation = _optional_int(item.get("rotation"))
                if rotation is not None:
                    return rotation % 360
    tags = stream.get("tags")
    if isinstance(tags, Mapping):
        rotation = _optional_int(tags.get("rotate"))
        if rotation is not None:
            return rotation % 360
    return 0
