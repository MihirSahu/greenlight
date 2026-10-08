from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from anyio import Path as AsyncPath

from greenlight_workflow import rendering as rendering_module
from greenlight_workflow import scene_detection as scene_detection_module
from greenlight_workflow.artifact_store import ArtifactStore, canonical_json
from greenlight_workflow.config import Settings
from greenlight_workflow.ingestion import SourceValidationError
from greenlight_workflow.rendering import (
    FRAMING_ARTIFACT_SCHEMA_VERSION,
    RENDER_DECISION_SCHEMA_VERSION,
    SCENE_ARTIFACT_SCHEMA_VERSION,
    RenderingService,
    ReviewedRenderDecision,
    _ass_time,
    _render_audio_stream_index,
    _tracking_expression,
    _video_timeline_offset_ms,
    build_ass_captions,
    build_video_filter,
    validate_rendered_media,
)


class ReviewedDecisionRepository:
    def __init__(
        self,
        preview: dict[str, Any],
        artifacts: dict[UUID, dict[str, Any]],
    ) -> None:
        self.preview = preview
        self.artifacts = artifacts

    async def get_candidate_artifact(
        self,
        _run_id: UUID,
        _candidate_id: UUID,
        artifact_id: UUID,
        _artifact_type: str,
    ) -> dict[str, Any] | None:
        if artifact_id == self.preview["id"]:
            return self.preview
        return self.artifacts.get(artifact_id)


class FinalRenderRepository:
    def __init__(self) -> None:
        self.persisted: list[dict[str, Any]] = []

    async def find_processing_artifact(self, *_args: object, **_kwargs: object) -> None:
        return None

    async def persist_processing_artifact(self, **kwargs: Any) -> UUID:
        self.persisted.append(kwargs)
        return uuid4()


def test_clean_caption_preset_groups_words_and_uses_clip_relative_times() -> None:
    result = build_ass_captions(
        [
            {"text": "Hello", "startMs": 10_000, "endMs": 10_500},
            {"text": "world.", "startMs": 10_600, "endMs": 11_000},
            {"text": "Next", "startMs": 11_100, "endMs": 11_500},
        ],
        clip_start_ms=10_000,
    )

    assert "Style: LowerThird" in result
    assert "Dialogue: 0,0:00:00.00,0:00:01.00" in result
    assert "Hello world." in result
    assert "Next" in result


def test_tracking_expression_uses_sample_times_and_clamps_crop() -> None:
    expression = _tracking_expression(
        [
            {"timeMs": 0, "centerX": 0.25},
            {"timeMs": 500, "centerX": 0.75},
        ]
    )

    assert "gte(t,0.500)" in expression
    assert "max(0,min(iw-ow" in expression


def test_video_filter_has_vertical_crop_and_burned_ass_captions(tmp_path) -> None:
    caption_path = tmp_path / "captions.ass"
    result = build_video_filter(
        {"mode": "center_crop", "samples": []},
        caption_path,
        width=360,
        height=640,
    )

    assert "crop=360:640" in result
    assert "ass=filename=" in result


def test_ass_time_uses_centisecond_precision() -> None:
    assert _ass_time(3_723_456) == "1:02:03.45"


@pytest.mark.asyncio
async def test_scene_detection_keeps_showinfo_messages_visible(monkeypatch) -> None:
    captured_arguments: list[str] = []

    async def fake_run_media_command(
        arguments: list[str], *, timeout_seconds: float
    ) -> SimpleNamespace:
        del timeout_seconds
        captured_arguments.extend(arguments)
        return SimpleNamespace(stderr=b"showinfo pts_time:1.250\nshowinfo pts_time:2.500")

    monkeypatch.setattr(scene_detection_module, "run_media_command", fake_run_media_command)
    service = RenderingService(Settings(), cast(Any, None))

    scenes = await service._detect_scenes(
        Path("source.mp4"),
        0,
        4_000,
        0.3,
        4,
        500,
    )

    assert captured_arguments[captured_arguments.index("-loglevel") + 1] == "info"
    assert captured_arguments[captured_arguments.index("-map") + 1] == "0:4"
    assert scenes == [1_750, 3_000]


def test_video_filter_preserves_a_late_video_stream_delay(tmp_path) -> None:
    result = build_video_filter(
        {"mode": "center_crop", "samples": []},
        tmp_path / "captions.ass",
        width=360,
        height=640,
        video_start_delay_ms=2_500,
    )

    assert "setpts=PTS-STARTPTS+2.500/TB" in result


def test_video_timeline_offset_is_relative_to_the_container_origin() -> None:
    assert (
        _video_timeline_offset_ms(
            {
                "timelineOriginMs": 1_000,
                "video": {"startTimeMs": 3_500},
            }
        )
        == 2_500
    )


def test_render_uses_the_audio_stream_selected_for_transcription() -> None:
    technical = {
        "primaryAudioStreamIndex": 1,
        "audio": [{"index": 1}, {"index": 3}],
    }

    assert (
        _render_audio_stream_index(
            {"transcription": {"audioStreamIndex": 3}},
            technical,
        )
        == 3
    )
    assert _render_audio_stream_index({}, technical) == 1
    assert (
        _render_audio_stream_index(
            {"transcription": {"audioStreamIndex": None}},
            technical,
        )
        == 1
    )


def test_rendered_media_probe_requires_expected_streams_and_profile() -> None:
    metadata = validate_rendered_media(
        {
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "h264",
                    "width": 360,
                    "height": 640,
                    "nb_read_packets": "450",
                    "start_time": "0.000000",
                    "duration": "15.000000",
                    "disposition": {"attached_pic": 0},
                },
                {
                    "codec_type": "audio",
                    "codec_name": "aac",
                    "nb_read_packets": "705",
                    "start_time": "0.000000",
                    "duration_ts": "720000",
                    "time_base": "1/48000",
                },
            ],
            "format": {"duration": "15.032"},
        },
        expected_width=360,
        expected_height=640,
        expected_duration_ms=15_000,
    )

    assert metadata == {
        "width": 360,
        "height": 640,
        "codec": "h264",
        "audioCodec": "aac",
        "durationMs": 15_032,
        "videoDurationMs": 15_000,
        "audioDurationMs": 15_000,
    }


def test_rendered_media_probe_rejects_audio_only_output() -> None:
    with pytest.raises(SourceValidationError, match="one video and one audio"):
        validate_rendered_media(
            {
                "streams": [{"codec_type": "audio", "codec_name": "aac"}],
                "format": {"duration": "15.0"},
            },
            expected_width=360,
            expected_height=640,
            expected_duration_ms=15_000,
        )


def test_rendered_media_probe_rejects_a_truncated_video_stream() -> None:
    with pytest.raises(SourceValidationError, match="video stream does not cover"):
        validate_rendered_media(
            {
                "streams": [
                    {
                        "codec_type": "video",
                        "codec_name": "h264",
                        "width": 360,
                        "height": 640,
                        "nb_read_packets": "30",
                        "start_time": "0.0",
                        "duration": "1.0",
                    },
                    {
                        "codec_type": "audio",
                        "codec_name": "aac",
                        "nb_read_packets": "705",
                        "start_time": "0.0",
                        "duration": "15.0",
                    },
                ],
                "format": {"duration": "15.0"},
            },
            expected_width=360,
            expected_height=640,
            expected_duration_ms=15_000,
        )


@pytest.mark.asyncio
async def test_render_probe_counts_packets_before_accepting_output(monkeypatch) -> None:
    captured_arguments: list[str] = []

    async def fake_run_media_command(
        arguments: list[str], *, timeout_seconds: float
    ) -> SimpleNamespace:
        del timeout_seconds
        captured_arguments.extend(arguments)
        return SimpleNamespace(
            stdout=b'{"streams":[{"codec_type":"video","codec_name":"h264",'
            b'"width":360,"height":640,"nb_read_packets":"450",'
            b'"start_time":"0.0","duration":"15.0"},'
            b'{"codec_type":"audio","codec_name":"aac",'
            b'"nb_read_packets":"705","start_time":"0.0",'
            b'"duration":"15.0"}],"format":{"duration":"15.0"}}'
        )

    monkeypatch.setattr(rendering_module, "run_media_command", fake_run_media_command)
    service = RenderingService(Settings(), cast(Any, None))

    await service._probe_rendered_media(
        Path("clip.mp4"),
        expected_width=360,
        expected_height=640,
        expected_duration_ms=15_000,
    )

    assert "-count_packets" in captured_arguments


@pytest.mark.asyncio
@pytest.mark.parametrize("effects_enabled", [False, True, 2])
async def test_final_render_loads_the_exact_reviewed_preview_sidecars(
    tmp_path,
    effects_enabled,
) -> None:
    work_root = tmp_path / "work"
    store = ArtifactStore(work_root)
    configuration_hash = "a" * 64
    sidecar_values = {
        "scene_manifest": canonical_json(
            {
                "schemaVersion": SCENE_ARTIFACT_SCHEMA_VERSION,
                "threshold": 0.3,
                "boundariesMs": [1_000],
            }
        ),
        "framing_manifest": canonical_json(
            {
                "schemaVersion": FRAMING_ARTIFACT_SCHEMA_VERSION,
                "mode": "center_crop",
                "samples": [],
            }
        ),
        "captions_ass": b"[V4+ Styles]\nStyle: LowerThird\n[Events]\n",
    }
    effects = {
        "schemaVersion": 1,
        "startMs": 1000,
        "endMs": 16000,
        "sceneFlipProbability": 50,
        "audioPitchSemitones": -1,
        "flipIntervalsMs": [[0, 1000]],
        "sourcePlan": None,
    }
    if effects_enabled == 2:
        effects.update(
            schemaVersion=2,
            overlayColor="#123456",
            overlayOpacity=20,
            colorFilter="cool",
            colorFilterStrength=60,
        )
    if effects_enabled:
        sidecar_values["effects_manifest"] = canonical_json(effects)
    references: dict[str, dict[str, str]] = {}
    durable: dict[UUID, dict[str, Any]] = {}
    for artifact_type, content in sidecar_values.items():
        path, checksum = store.write_content_addressed(
            work_root / "reviewed" / artifact_type,
            content,
            ".ass" if artifact_type == "captions_ass" else ".json",
        )
        artifact_id = uuid4()
        relative_path = store.relative(path)
        references[artifact_type] = {
            "artifactId": str(artifact_id),
            "path": relative_path,
            "checksum": checksum,
        }
        durable[artifact_id] = {
            "path": relative_path,
            "checksum": checksum,
            "configuration_hash": configuration_hash,
        }
    preview_path, preview_checksum = store.write_content_addressed(
        work_root / "reviewed" / "preview",
        b"reviewed-preview",
        ".mp4",
    )
    preview_id = uuid4()
    repository = ReviewedDecisionRepository(
        {
            "id": preview_id,
            "path": store.relative(preview_path),
            "checksum": preview_checksum,
            "configuration_hash": configuration_hash,
            "metadata": {
                "renderDecision": {
                    "schemaVersion": 2 if effects_enabled else RENDER_DECISION_SCHEMA_VERSION,
                    "artifacts": references,
                }
            },
        },
        durable,
    )
    service = RenderingService(
        Settings(
            source_root=tmp_path / "source",
            work_root=work_root,
            output_root=tmp_path / "output",
        ),
        cast(Any, repository),
    )

    decision = await service._load_reviewed_render_decision(
        uuid4(),
        uuid4(),
        preview_artifact_id=preview_id,
        expected_preview_checksum=preview_checksum,
    )

    assert decision.preview_artifact_id == preview_id
    assert decision.preview_checksum == preview_checksum
    assert decision.scenes == [1_000]
    assert decision.framing["mode"] == "center_crop"
    assert decision.artifact_references == references
    assert decision.effects == (effects if effects_enabled else {})
    if effects_enabled:
        del references["effects_manifest"]
        with pytest.raises(SourceValidationError, match="incomplete"):
            await service._load_reviewed_render_decision(
                uuid4(),
                uuid4(),
                preview_artifact_id=preview_id,
                expected_preview_checksum=preview_checksum,
            )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode,scale,effects_enabled",
    [
        ("center_crop", None, False),
        ("fit_blur", None, False),
        ("center_crop", 0.75, False),
        ("fit_blur", None, True),
        ("fit_blur", None, 2),
        ("center_crop", 0.75, 2),
    ],
)
@pytest.mark.parametrize("branding_enabled", [False, True])
async def test_final_render_does_not_recompute_reviewed_media_decisions(
    mode,
    scale,
    effects_enabled,
    branding_enabled,
    tmp_path,
    monkeypatch,
) -> None:
    work_root = tmp_path / "w"
    source_root = tmp_path / "s"
    source_root.mkdir(parents=True)
    source_path = source_root / "source.mp4"
    source_path.write_bytes(b"source")
    caption_path = work_root / "reviewed.ass"
    caption_path.parent.mkdir(parents=True)
    caption_path.write_text(
        "[V4+ Styles]\nStyle: LowerThird\n[Events]\n",
        encoding="utf-8",
    )
    preview_id = uuid4()
    from greenlight_workflow.artifact_store import sha256_bytes
    from greenlight_workflow.video_branding import CHERRY_ICON, branding_ass

    branding = (
        {
            "schemaVersion": 1,
            "titleBannerEnabled": True,
            "cherbiWatermarkEnabled": True,
            "bannerTitle": "Frozen scene title",
            "iconChecksum": sha256_bytes(CHERRY_ICON.read_bytes()),
        }
        if branding_enabled
        else {}
    )
    brand_path = work_root / "reviewed-brand.ass"
    brand_path.write_text(branding_ass(branding, 15000) if branding else "")
    reviewed = ReviewedRenderDecision(
        preview_artifact_id=preview_id,
        preview_checksum="b" * 64,
        preview_configuration_hash="c" * 64,
        scenes=[1_000],
        framing={"mode": mode, "samples": [], **({"centerCropScale": scale} if scale else {})},
        caption_path=caption_path,
        artifact_references={
            "scene_manifest": {
                "artifactId": str(uuid4()),
                "path": "scene",
                "checksum": "d" * 64,
            },
            "framing_manifest": {
                "artifactId": str(uuid4()),
                "path": "framing",
                "checksum": "e" * 64,
            },
            "captions_ass": {
                "artifactId": str(uuid4()),
                "path": "captions",
                "checksum": "f" * 64,
            },
        },
        branding=branding,
        branding_path=brand_path if branding else None,
        icon_path=CHERRY_ICON if branding else None,
        effects={
            "schemaVersion": 2 if effects_enabled == 2 else 1,
            "startMs": 1000,
            "endMs": 16000,
            "flipIntervalsMs": [[0, 1000], [2000, 15000]],
            "audioPitchSemitones": 2,
            **(
                {
                    "overlayColor": "#123456",
                    "overlayOpacity": 20,
                    "colorFilter": "cool",
                    "colorFilterStrength": 60,
                }
                if effects_enabled == 2
                else {}
            ),
        }
        if effects_enabled
        else {},
    )
    repository = FinalRenderRepository()
    service = RenderingService(
        Settings(
            source_root=source_root,
            work_root=work_root,
            output_root=tmp_path / "o",
        ),
        cast(Any, repository),
    )

    async def load_reviewed(*_args: object, **_kwargs: object) -> ReviewedRenderDecision:
        return reviewed

    async def forbidden(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("final rendering recomputed a reviewed media decision")

    async def validate_source(*_args: object, **_kwargs: object) -> Any:
        return source_path.stat()

    captured_ffmpeg: list[str] = []

    async def render(arguments: list[str], **_kwargs: object) -> SimpleNamespace:
        captured_ffmpeg.extend(arguments)
        target = AsyncPath(arguments[-1])
        await target.parent.mkdir(parents=True, exist_ok=True)
        await target.write_bytes(b"final-video")
        return SimpleNamespace(stdout=b"", stderr=b"")

    async def probe(*_args: object, **_kwargs: object) -> dict[str, object]:
        return {
            "width": 1080,
            "height": 1920,
            "codec": "h264",
            "audioCodec": "aac",
            "durationMs": 15_000,
            "videoDurationMs": 15_000,
            "audioDurationMs": 15_000,
            "audioChannels": 2,
            "audioSampleRate": 48000,
        }

    monkeypatch.setattr(service, "_load_reviewed_render_decision", load_reviewed)
    monkeypatch.setattr(service, "_detect_scenes", forbidden)
    monkeypatch.setattr(service._scene_metadata, "banner_title", forbidden)
    monkeypatch.setattr(rendering_module, "source_scene_map", forbidden)
    monkeypatch.setattr(service, "_build_framing", forbidden)
    monkeypatch.setattr(service._subtitle_translator, "translate", forbidden)
    monkeypatch.setattr(service, "_validate_source", validate_source)
    monkeypatch.setattr(service, "_probe_rendered_media", probe)
    monkeypatch.setattr(rendering_module, "run_media_command", render)
    monkeypatch.setattr(rendering_module, "configuration_hash", lambda _value: "cfg")
    candidate_id = uuid4()
    technical = {
        "timelineOriginMs": 0,
        "primaryVideoStreamIndex": 0,
        "primaryAudioStreamIndex": 1,
        "video": {"startTimeMs": 0},
        "audio": [{"index": 1}],
        "streams": [
            {"index": 0, "type": "video", "startTimeMs": 0, "durationMs": 60_000},
            {"index": 1, "type": "audio", "startTimeMs": 0, "durationMs": 60_000},
        ],
        "durationMs": 60_000,
    }

    await service._render_candidate(
        run_id=uuid4(),
        source_id=uuid4(),
        execution_fence=73,
        candidate={
            "id": candidate_id,
            "approved_preview_artifact_id": preview_id,
            "approved_preview_checksum": reviewed.preview_checksum,
            "start_ms": 1_000,
            "end_ms": 16_000,
            "original_path": "source.mp4",
            "configuration": {"transcription": {"audioStreamIndex": 1}},
            "render_configuration": {
                "framingMode": mode,
                **(
                    {
                        "brandingPolicyVersion": 1,
                        "titleBannerEnabled": False,
                        "cherbiWatermarkEnabled": False,
                    }
                    if branding_enabled
                    else {}
                ),
                **(
                    {
                        "effectsPolicyVersion": 2 if effects_enabled == 2 else 1,
                        "sceneFlipProbability": 0,
                        "audioPitchSemitones": -3,
                        # Settings differ from the reviewed preview; the preview wins.
                        "overlayColor": "#FFFFFF",
                        "overlayOpacity": 40,
                        "colorFilter": "warm",
                        "colorFilterStrength": 100,
                    }
                    if effects_enabled
                    else {}
                ),
                # The approved preview's scale wins over any recomputed preset.
                **({"centerCropScale": 0.5} if scale else {}),
                **(
                    {"mediaPolicyVersion": 2, "subtitleLanguage": "en", "subtitleModel": "test"}
                    if mode == "fit_blur"
                    else {}
                ),
                "sceneThreshold": 0.3,
                "faceSampleIntervalMs": 500,
                "preview": {"width": 360, "height": 640, "crf": 28},
                "final": {"width": 1080, "height": 1920, "crf": 20},
            },
        },
        source_technical_metadata=technical,
        final=True,
    )

    video_filter = captured_ffmpeg[captured_ffmpeg.index("-vf") + 1]
    assert ("gblur=" in video_filter) == (mode == "fit_blur" or scale is not None)
    if scale:
        assert ("scale=810:1260:" if branding_enabled else "scale=810:1440:") in video_filter
    assert "reviewed.ass" in video_filter
    assert ("hflip=" in video_filter) == bool(effects_enabled)
    if effects_enabled == 2:
        assert "colorchannelmixer=rr=0.940000:bb=1.060000" in video_filter
        assert "color=0x123456@0.20" in video_filter
        assert video_filter.index("hflip=") < video_filter.index("colorchannelmixer=")
        assert video_filter.index("colorchannelmixer=") < video_filter.index("drawbox=")
        assert video_filter.index("drawbox=") < video_filter.index("ass=")
    else:
        assert ("drawbox=" in video_filter) == branding_enabled
        assert "colorchannelmixer=" not in video_filter
    audio_filter = captured_ffmpeg[captured_ffmpeg.index("-af") + 1]
    if effects_enabled:
        from greenlight_workflow.scene_effects import build_audio_filter

        assert audio_filter == build_audio_filter(2)
        assert video_filter.index("hflip=") < video_filter.index("ass=")
    else:
        assert audio_filter == "loudnorm=I=-16:TP=-1.5:LRA=11"
    if mode == "fit_blur":
        assert captured_ffmpeg[captured_ffmpeg.index("-ac") + 1] == "2"
        assert captured_ffmpeg[captured_ffmpeg.index("-ar") + 1] == "48000"
    assert repository.persisted[-1]["artifact_type"] == "final_video"
    assert repository.persisted[-1]["metadata"]["reviewedPreviewArtifactId"] == str(preview_id)
    assert ("reviewed-brand.ass" in video_filter) == branding_enabled
    assert ("cherbi-cherries.png" in video_filter) == branding_enabled
    assert ("pad=1080:1920:0:240" in video_filter) == branding_enabled


@pytest.mark.asyncio
async def test_face_tracking_uses_an_explicitly_mapped_proxy_stream(
    tmp_path,
    monkeypatch,
) -> None:
    source_path = tmp_path / "source.mp4"
    source_path.write_bytes(b"source")
    model_path = tmp_path / "face.tflite"
    model_path.write_bytes(b"model")
    settings = Settings(
        work_root=tmp_path / "work",
        source_root=tmp_path / "source-root",
        output_root=tmp_path / "output",
        mediapipe_face_detector_model=model_path,
    )
    service = RenderingService(settings, cast(Any, None))
    commands: list[list[str]] = []

    async def fake_run_media_command(
        arguments: list[str], *, timeout_seconds: float
    ) -> SimpleNamespace:
        del timeout_seconds
        commands.append(arguments)
        if arguments[0] == settings.ffmpeg_path:
            proxy = AsyncPath(arguments[-1])
            await proxy.parent.mkdir(parents=True, exist_ok=True)
            await proxy.write_bytes(b"proxy")
            return SimpleNamespace(stdout=b"", stderr=b"")
        return SimpleNamespace(
            stdout=(
                b'{"mode":"single_face_tracking","requestedMode":"single_face_tracking",'
                b'"fallbackReason":null,"samples":[]}'
            ),
            stderr=b"",
        )

    monkeypatch.setattr(rendering_module, "run_media_command", fake_run_media_command)
    monkeypatch.setattr(
        rendering_module.importlib.metadata,
        "version",
        lambda _package: "0.10.35",
    )

    result = await service._build_framing(
        source_path,
        5_000,
        15_000,
        [2_000],
        {
            "framingMode": "single_face_tracking",
            "faceDetectorModelChecksum": await rendering_module.sha256_file(model_path),
            "mediaPipeVersion": "0.10.35",
            "faceSampleIntervalMs": 500,
        },
        4,
    )

    proxy_command, worker_command = commands
    assert proxy_command[proxy_command.index("-map") + 1] == "0:4"
    assert "CAP_PROP_VIDEO_STREAM" not in " ".join(worker_command)
    assert worker_command[worker_command.index("--start-ms") + 1] == "0"
    assert worker_command[worker_command.index("--end-ms") + 1] == "10000"
    assert result["mode"] == "single_face_tracking"
    assert not await AsyncPath(proxy_command[-1]).exists()
