from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest

import greenlight_workflow.ingestion as ingestion_module
from greenlight_workflow.config import Settings
from greenlight_workflow.graph import CURRENT_GRAPH_VERSION, WorkflowContext, build_graph
from greenlight_workflow.ingestion import (
    AnalysisAudioSelection,
    IngestionService,
    SourceScanner,
    SourceValidationError,
    analysis_audio_configuration,
    configuration_hash,
    content_addressed_artifact_path,
    normalize_probe_metadata,
    select_analysis_audio_stream,
    transcript_configuration_hash,
    validate_transcript_summary,
)
from greenlight_workflow.repository import RepositoryUnavailableError


class ScanRepository:
    def __init__(self) -> None:
        self.registrations: list[dict[str, object]] = []

    async def register_discovered_source(self, **values: object) -> bool:
        self.registrations.append(values)
        return True


class UnavailableScanRepository(ScanRepository):
    async def register_discovered_source(self, **_values: object) -> bool:
        raise RepositoryUnavailableError("PostgreSQL is unavailable")


@pytest.mark.asyncio
async def test_scanner_registers_supported_owned_media_by_content_hash(tmp_path: Path) -> None:
    source_root = tmp_path / "sources"
    source_root.mkdir()
    media = source_root / "talk.MP4"
    media.write_bytes(b"owned-media")
    (source_root / "notes.txt").write_text("not media", encoding="utf-8")
    repository = ScanRepository()
    scanner = SourceScanner(
        Settings(
            source_root=source_root,
            work_root=tmp_path / "work",
            output_root=tmp_path / "output",
        ),
        cast(Any, repository),
    )

    result = await scanner.scan()

    assert result.scanned == 1
    assert result.registered == 1
    assert repository.registrations[0]["original_path"] == "talk.MP4"
    assert repository.registrations[0]["content_hash"] == hashlib.sha256(b"owned-media").hexdigest()


@pytest.mark.asyncio
async def test_scanner_propagates_repository_outages(tmp_path: Path) -> None:
    source_root = tmp_path / "sources"
    source_root.mkdir()
    (source_root / "talk.mp4").write_bytes(b"owned-media")
    scanner = SourceScanner(
        Settings(
            source_root=source_root,
            work_root=tmp_path / "work",
            output_root=tmp_path / "output",
        ),
        cast(Any, UnavailableScanRepository()),
    )

    with pytest.raises(RepositoryUnavailableError):
        await scanner.scan()


def test_probe_metadata_requires_video_and_normalizes_duration() -> None:
    result = normalize_probe_metadata(
        {
            "format": {"duration": "12.345", "format_name": "mov,mp4"},
            "streams": [
                {
                    "index": 0,
                    "codec_type": "video",
                    "codec_name": "h264",
                    "width": 1920,
                    "height": 1080,
                    "avg_frame_rate": "30000/1001",
                    "side_data_list": [{"rotation": -90}],
                },
                {
                    "index": 1,
                    "codec_type": "audio",
                    "codec_name": "aac",
                    "channels": 2,
                },
            ],
        }
    )

    assert result["durationMs"] == 12345
    assert result["streamCount"] == 2
    assert cast(dict[str, object], result["video"])["width"] == 1920
    assert cast(dict[str, object], result["video"])["rotationDegrees"] == 270
    assert result["primaryVideoStreamIndex"] == 0
    assert result["primaryAudioStreamIndex"] == 1

    with pytest.raises(SourceValidationError, match="video stream"):
        normalize_probe_metadata(
            {"format": {"duration": "1"}, "streams": [{"codec_type": "audio"}]}
        )


def test_probe_ignores_cover_art_and_prefers_default_timeline_streams() -> None:
    result = normalize_probe_metadata(
        {
            "format": {"duration": "30", "start_time": "10"},
            "streams": [
                {
                    "index": 0,
                    "codec_type": "video",
                    "disposition": {"attached_pic": 1, "default": 1},
                    "width": 1200,
                    "height": 1200,
                },
                {
                    "index": 1,
                    "codec_type": "video",
                    "disposition": {"default": 0},
                    "start_time": "10",
                    "width": 1280,
                    "height": 720,
                },
                {
                    "index": 2,
                    "codec_type": "video",
                    "disposition": {"default": 1},
                    "start_time": "10",
                    "width": 1920,
                    "height": 1080,
                },
                {
                    "index": 3,
                    "codec_type": "audio",
                    "disposition": {"default": 0},
                    "start_time": "10",
                    "tags": {"language": "en"},
                },
                {
                    "index": 4,
                    "codec_type": "audio",
                    "disposition": {"default": 1},
                    "start_time": "12.5",
                    "tags": {"language": "es"},
                },
            ],
        }
    )

    assert result["primaryVideoStreamIndex"] == 2
    assert result["primaryAudioStreamIndex"] == 4
    assert result["analysisTimelineOffsetMs"] == 2500
    assert cast(dict[str, object], result["video"])["width"] == 1920

    selected = select_analysis_audio_stream(result, None)
    configured = select_analysis_audio_stream(result, 3)
    assert selected == AnalysisAudioSelection(stream_index=4, timeline_offset_ms=2500)
    assert configured == AnalysisAudioSelection(stream_index=3, timeline_offset_ms=0)

    with pytest.raises(SourceValidationError, match="timeline video"):
        normalize_probe_metadata(
            {
                "format": {"duration": "30"},
                "streams": [
                    {
                        "index": 0,
                        "codec_type": "video",
                        "disposition": {"attached_pic": 1},
                    },
                    {"index": 1, "codec_type": "audio"},
                ],
            }
        )


def test_probe_duration_fallback_includes_stream_timeline_offsets() -> None:
    result = normalize_probe_metadata(
        {
            "format": {"start_time": "10"},
            "streams": [
                {
                    "index": 0,
                    "codec_type": "video",
                    "start_time": "10",
                    "duration": "20",
                },
                {
                    "index": 1,
                    "codec_type": "audio",
                    "start_time": "12.5",
                    "duration": "20",
                },
            ],
        }
    )

    assert result["durationMs"] == 22500


def test_audio_cache_identity_includes_stream_and_timeline_selection() -> None:
    primary = configuration_hash(analysis_audio_configuration(AnalysisAudioSelection(4, 2500)))
    alternate = configuration_hash(analysis_audio_configuration(AnalysisAudioSelection(3, 0)))

    assert primary != alternate


class CachedTranscriptRepository:
    def __init__(self, artifact_path: str, checksum: str) -> None:
        self.artifact_path = artifact_path
        self.checksum = checksum
        self.persisted: dict[str, object] | None = None

    async def get_ingestion_inputs(self, *_args: object) -> dict[str, object]:
        return {
            "original_path": "talk.mp4",
            "content_hash": hashlib.sha256(b"source").hexdigest(),
            "file_size_bytes": len(b"source"),
            "configuration": {},
            "technical_metadata": {
                "primaryAudioStreamIndex": 1,
                "audio": [{"index": 1, "timelineOffsetMs": 0, "default": True}],
            },
        }

    async def find_cached_transcript(self, *_args: object) -> dict[str, object]:
        return {
            "artifact_path": self.artifact_path,
            "checksum": self.checksum,
            "model": "large-v3",
            "language": "en",
            "duration_ms": 1000,
            "word_count": 2,
        }

    async def find_cached_artifact(self, *_args: object) -> None:
        return None

    async def persist_transcript(self, **values: object) -> object:
        self.persisted = values
        return uuid4()


@pytest.mark.asyncio
async def test_transcriber_reuses_verified_source_configuration_cache(tmp_path: Path) -> None:
    source_root = tmp_path / "sources"
    work_root = tmp_path / "work"
    output_root = tmp_path / "output"
    source_id = uuid4()
    source_root.mkdir()
    (source_root / "talk.mp4").write_bytes(b"source")
    transcript_path = work_root / "sources" / str(source_id) / "cached.json"
    transcript_path.parent.mkdir(parents=True)
    payload = json.dumps({"words": [{}, {}]}).encode()
    transcript_path.write_bytes(payload)
    repository = CachedTranscriptRepository(
        f"sources/{source_id}/cached.json",
        hashlib.sha256(payload).hexdigest(),
    )
    service = IngestionService(
        Settings(
            source_root=source_root,
            work_root=work_root,
            output_root=output_root,
        ),
        cast(Any, repository),
    )

    result = await service.transcribe(
        {
            "workflow_run_id": str(uuid4()),
            "source_id": str(source_id),
            "config_revision": 1,
        },
        99,
    )

    assert result["transcript_id"]
    assert repository.persisted is not None
    assert repository.persisted["cached"] is True


class ChangedSourceRepository(CachedTranscriptRepository):
    async def get_ingestion_inputs(self, *_args: object) -> dict[str, object]:
        return {
            "original_path": "talk.mp4",
            "content_hash": hashlib.sha256(b"original").hexdigest(),
            "file_size_bytes": len(b"changed!"),
            "configuration": {},
        }


class AudioPersistenceProbeRepository(CachedTranscriptRepository):
    def __init__(self, artifact_path: str, checksum: str) -> None:
        super().__init__(artifact_path, checksum)
        self.audio_persistence: dict[str, object] | None = None

    async def find_cached_transcript(self, *_args: object) -> None:
        return None

    async def find_cached_artifact(self, *_args: object) -> dict[str, object]:
        return {"path": self.artifact_path, "checksum": self.checksum}

    async def persist_analysis_audio(self, **values: object) -> None:
        self.audio_persistence = values
        raise RuntimeError("audio persisted before transcription")


class AudioCommandRepository(CachedTranscriptRepository):
    async def get_ingestion_inputs(self, *_args: object) -> dict[str, object]:
        values = await super().get_ingestion_inputs()
        values["configuration"] = {"transcription": {"audioStreamIndex": 3}}
        values["technical_metadata"] = {
            "primaryAudioStreamIndex": 4,
            "audio": [
                {"index": 3, "timelineOffsetMs": 0, "default": False},
                {"index": 4, "timelineOffsetMs": 2500, "default": True},
            ],
        }
        return values

    async def find_cached_transcript(self, *_args: object) -> None:
        return None

    async def find_cached_artifact(self, *_args: object) -> None:
        return None


@pytest.mark.asyncio
async def test_transcriber_revalidates_source_identity_after_checkpoint_resume(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "sources"
    source_root.mkdir()
    (source_root / "talk.mp4").write_bytes(b"changed!")
    service = IngestionService(
        Settings(
            source_root=source_root,
            work_root=tmp_path / "work",
            output_root=tmp_path / "output",
        ),
        cast(Any, ChangedSourceRepository("unused.json", "a" * 64)),
    )

    with pytest.raises(SourceValidationError, match="content changed"):
        await service.transcribe(
            {
                "workflow_run_id": str(uuid4()),
                "source_id": str(uuid4()),
                "config_revision": 1,
            },
            99,
        )


@pytest.mark.asyncio
async def test_transcriber_persists_prepared_audio_before_starting_whisper(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "sources"
    work_root = tmp_path / "work"
    source_id = uuid4()
    source_root.mkdir()
    (source_root / "talk.mp4").write_bytes(b"source")
    audio_path = work_root / "sources" / str(source_id) / "cached.wav"
    audio_path.parent.mkdir(parents=True)
    audio_path.write_bytes(b"prepared-audio")
    audio_checksum = hashlib.sha256(b"prepared-audio").hexdigest()
    repository = AudioPersistenceProbeRepository(
        f"sources/{source_id}/cached.wav",
        audio_checksum,
    )
    service = IngestionService(
        Settings(
            source_root=source_root,
            work_root=work_root,
            output_root=tmp_path / "output",
        ),
        cast(Any, repository),
    )

    with pytest.raises(RuntimeError, match="audio persisted before transcription"):
        await service.transcribe(
            {
                "workflow_run_id": str(uuid4()),
                "source_id": str(source_id),
                "config_revision": 1,
            },
            99,
        )

    assert repository.audio_persistence is not None
    assert repository.audio_persistence["cached"] is True


@pytest.mark.asyncio
async def test_transcriber_maps_the_configured_audio_stream_explicitly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root = tmp_path / "sources"
    source_root.mkdir()
    source_path = source_root / "talk.mp4"
    source_path.write_bytes(b"source")
    repository = AudioCommandRepository("unused", "a" * 64)
    commands: list[list[str]] = []

    async def hash_file(path: Path) -> str:
        assert path == source_path
        return hashlib.sha256(b"source").hexdigest()

    async def capture_command(arguments: object, **_kwargs: object) -> None:
        command = list(cast(Any, arguments))
        commands.append(command)
        raise RuntimeError("stop after ffmpeg command capture")

    monkeypatch.setattr(ingestion_module, "sha256_file", hash_file)
    monkeypatch.setattr(ingestion_module, "run_media_command", capture_command)
    service = IngestionService(
        Settings(
            source_root=source_root,
            work_root=tmp_path / "work",
            output_root=tmp_path / "output",
        ),
        cast(Any, repository),
    )

    with pytest.raises(RuntimeError, match="command capture"):
        await service.transcribe(
            {
                "workflow_run_id": str(uuid4()),
                "source_id": str(uuid4()),
                "config_revision": 1,
            },
            99,
        )

    assert commands[0][commands[0].index("-map") + 1] == "0:3"


class GraphIngestion:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    async def probe(self, _state: object, fence: int) -> dict[str, object]:
        self.calls.append(("probe", fence))
        return {"source_duration_ms": 1000}

    async def transcribe(self, _state: object, fence: int) -> dict[str, object]:
        self.calls.append(("transcribe", fence))
        return {"transcript_id": str(uuid4()), "transcript_chunk_count": 0}


@pytest.mark.asyncio
async def test_stage_two_graph_uses_runtime_only_ingestion_context() -> None:
    ingestion = GraphIngestion()
    state: dict[str, object] = {
        "workflow_run_id": str(uuid4()),
        "source_id": str(uuid4()),
        "graph_version": CURRENT_GRAPH_VERSION,
        "config_revision": 1,
        "review_complete": True,
        "phase_trace": [],
    }

    result = await build_graph().ainvoke(
        state,
        config={"configurable": {"execution_fence": 73}},
        context=WorkflowContext(ingestion=cast(Any, ingestion), execution_fence=73),
    )

    assert ingestion.calls == [("probe", 73), ("transcribe", 73)]
    assert "execution_fence" not in result


def test_configuration_hash_is_stable_across_key_order() -> None:
    assert configuration_hash({"model": "large-v3", "beam": 5}) == configuration_hash(
        {"beam": 5, "model": "large-v3"}
    )


def test_transcript_cache_key_versions_the_processor_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ingestion_module, "version", lambda _name: "1.2.3")
    first = transcript_configuration_hash({"model": "large-v3"}, "a" * 64)
    monkeypatch.setattr(ingestion_module, "version", lambda _name: "1.2.4")
    upgraded = transcript_configuration_hash({"model": "large-v3"}, "a" * 64)

    assert first != upgraded


def test_regenerated_artifacts_use_immutable_content_addressed_paths(
    tmp_path: Path,
) -> None:
    first = content_addressed_artifact_path(tmp_path, "a" * 64, ".json")
    regenerated = content_addressed_artifact_path(tmp_path, "b" * 64, ".json")

    assert first != regenerated
    assert first.name == f"{'a' * 64}.json"


def test_artifact_writes_reject_symlinked_parents_outside_work_root(
    tmp_path: Path,
) -> None:
    work_root = tmp_path / "work"
    outside_root = tmp_path / "outside"
    work_root.mkdir()
    outside_root.mkdir()
    linked_sources = work_root / "sources"
    if os.name == "nt":
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(linked_sources), str(outside_root)],
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            pytest.skip(f"Directory junctions are unavailable: {result.stderr}")
    else:
        linked_sources.symlink_to(outside_root, target_is_directory=True)

    service = IngestionService(
        Settings(
            source_root=tmp_path / "source-media",
            work_root=work_root,
            output_root=tmp_path / "output",
        ),
        cast(Any, object()),
    )

    with pytest.raises(SourceValidationError, match="symbolic link|outside WORK_ROOT"):
        service._atomic_write_artifact(
            work_root / "sources" / "source-id" / "probe.json",
            b"probe",
        )

    assert not (outside_root / "source-id").exists()


def test_snapshot_blank_language_also_enables_auto_detection(tmp_path: Path) -> None:
    service = IngestionService(
        Settings(
            source_root=tmp_path / "sources",
            work_root=tmp_path / "work",
            output_root=tmp_path / "output",
        ),
        cast(Any, object()),
    )

    config = service._transcription_config({"transcription": {"language": "  "}})

    assert config["language"] is None


def test_invalid_configured_audio_stream_index_is_rejected(tmp_path: Path) -> None:
    service = IngestionService(
        Settings(
            source_root=tmp_path / "sources",
            work_root=tmp_path / "work",
            output_root=tmp_path / "output",
        ),
        cast(Any, object()),
    )

    with pytest.raises(SourceValidationError, match="audio stream index"):
        service._transcription_config({"transcription": {"audioStreamIndex": "commentary"}})


def test_missing_snapshot_values_use_graph_contract_defaults_not_live_environment(
    tmp_path: Path,
) -> None:
    service = IngestionService(
        Settings(
            source_root=tmp_path / "sources",
            work_root=tmp_path / "work",
            output_root=tmp_path / "output",
            whisper_model="turbo",
            whisper_language="fr",
        ),
        cast(Any, object()),
    )

    config = service._transcription_config({})

    assert config["model"] == "large-v3"
    assert config["language"] is None


def test_transcript_summary_requires_a_valid_checksum() -> None:
    validate_transcript_summary(
        {
            "language": "en",
            "durationMs": 1000,
            "wordCount": 2,
            "checksum": "a" * 64,
        }
    )

    with pytest.raises(SourceValidationError, match="checksum"):
        validate_transcript_summary(
            {
                "language": "en",
                "durationMs": 1000,
                "wordCount": 2,
                "checksum": "invalid",
            }
        )
