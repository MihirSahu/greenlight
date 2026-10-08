"""Tiny generated fixtures only: no application services, providers, or user media."""

from __future__ import annotations

import array
import json
import math
import os
import shutil
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from greenlight_workflow.artifact_store import ArtifactStore, canonical_json
from greenlight_workflow.config import Settings
from greenlight_workflow.ingestion import sha256_file
from greenlight_workflow.media_process import run_media_command
from greenlight_workflow.rendering import RenderingService, build_ass_captions, build_video_filter
from greenlight_workflow.scene_detection import detect_scenes
from greenlight_workflow.subtitle_translation import SubtitleTranslator


@pytest.fixture
async def ffmpeg_tools() -> tuple[str, str]:
    ffmpeg = os.environ.get("TEST_FFMPEG_PATH") or shutil.which("ffmpeg")
    ffprobe = os.environ.get("TEST_FFPROBE_PATH") or shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("FFmpeg and ffprobe are required for synthetic media checks")
    result = await run_media_command([ffmpeg, "-hide_banner", "-filters"])
    if b" ass " not in result.stdout:
        pytest.skip("FFmpeg must include libass; use TEST_FFMPEG_PATH to select a build")
    return ffmpeg, ffprobe


@pytest.mark.parametrize(
    "sar,language,dialogue,chaptered,effects_enabled,branding_enabled",
    [
        (1, "english", ("excellent", "job"), False, False, False),
        (2, "japanese", ("素晴らしい", "仕事"), False, False, False),
        (1, "english", ("excelente", "trabajo"), False, False, False),
        (1, "japanese", ("素晴らしい", "仕事"), True, False, False),
        (1, "english", ("excellent", "job"), False, True, False),
        (1, "english", ("excellent", "job"), False, False, True),
    ],
)
async def test_full_edges_captions_and_persisted_duration(
    tmp_path: Path,
    ffmpeg_tools,
    sar: int,
    language: str,
    dialogue: tuple[str, str],
    chaptered: bool,
    effects_enabled: bool,
    branding_enabled: bool,
) -> None:
    ffmpeg, ffprobe = ffmpeg_tools
    source_root = tmp_path / "s"
    source_root.mkdir()
    source = source_root / ("fixture.mkv" if chaptered else "fixture.mp4")
    chapters = tmp_path / "chapters.txt"
    chapters.write_text(
        ";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=2000\ntitle=Opening\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=2000\nEND=3000\ntitle=Next scene\n"
    )
    # Colored objects at both edges would disappear under the previous center crop.
    await run_media_command(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=green:s=320x180:r=30:d=3,drawbox=x=0:y=0:w=40:h=ih:color=red:t=fill,"
            f"drawbox=x=280:y=0:w=40:h=ih:color=blue:t=fill,setsar={sar}",
            "-f",
            "lavfi",
            "-i",
            "aevalsrc=0|0|0.2*sin(2*PI*440*t)|0|0|0:s=48000:d=3:c=5.1",
            *(["-i", str(chapters), "-map_chapters", "2"] if chaptered else []),
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(source),
        ]
    )
    store = ArtifactStore(tmp_path / "w")
    transcript, checksum = store.write_content_addressed(
        store.root,
        canonical_json(
            {
                "language": language,
                "words": [
                    {
                        "index": 0,
                        "text": dialogue[0],
                        "startMs": 400,
                        "endMs": 400,
                    },
                    {
                        "index": 1,
                        "text": dialogue[1],
                        "startMs": 400,
                        "endMs": 1000,
                    },
                    {"index": 2, "text": "UNSELECTED", "startMs": 2200, "endMs": 2500},
                ],
            }
        ),
        ".json",
    )
    repo = AsyncMock()
    repo.find_processing_artifact.return_value = None
    repo.persist_processing_artifact.side_effect = lambda **_: uuid4()
    service = RenderingService(
        Settings(
            _env_file=None,
            source_root=source_root,
            work_root=store.root,
            output_root=tmp_path / "o",
            ffmpeg_path=ffmpeg,
            ffprobe_path=ffprobe,
        ),
        repo,
    )
    translation_requests = []

    def translate(request: httpx.Request) -> httpx.Response:
        translation_requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "output": [
                    {
                        "content": [
                            {
                                "type": "output_text",
                                "text": json.dumps(
                                    {"language": "en", "cues": [{"id": 0, "text": "excellent job"}]}
                                ),
                            }
                        ]
                    }
                ],
            },
        )

    service._subtitle_translator = SubtitleTranslator(
        "test", store, transport=httpx.MockTransport(translate)
    )
    candidate: dict[str, Any] = {
        "id": uuid4(),
        "publication_metadata": {"title": "The Presenter Takes the Stage"},
        "start_ms": 400,
        "end_ms": 1900,
        "start_word_index": 0,
        "end_word_index": 2,
        "original_path": source.name,
        "content_hash": await sha256_file(source),
        "file_size_bytes": source.stat().st_size,
        "transcript_artifact_path": store.relative(transcript),
        "transcript_checksum": checksum,
        "configuration": {"transcription": {"audioStreamIndex": 1}},
        "render_configuration": {
            **(
                {
                    "brandingPolicyVersion": 1,
                    "titleBannerEnabled": True,
                    "cherbiWatermarkEnabled": True,
                    "metadataModel": "frozen-model",
                }
                if branding_enabled
                else {}
            ),
            **(
                {"effectsPolicyVersion": 1, "sceneFlipProbability": 100, "audioPitchSemitones": 1.5}
                if effects_enabled
                else {}
            ),
            "clipPolicyVersion": 2,
            "mediaPolicyVersion": 2,
            "subtitleLanguage": "en",
            "subtitleModel": "test-model",
            "audioChannels": 2,
            "audioSampleRate": 48000,
            "framingMode": "fit_blur",
            "sceneThreshold": 0.3,
            "faceSampleIntervalMs": 500,
            "preview": {"width": 180, "height": 320, "crf": 20},
            "final": {"width": 360, "height": 640, "crf": 20},
        },
    }
    await service._render_candidate(
        run_id=uuid4(),
        source_id=uuid4(),
        execution_fence=1,
        candidate=candidate,
        final=False,
        source_technical_metadata={
            "primaryVideoStreamIndex": 0,
            "primaryAudioStreamIndex": 1,
            "video": {"startTimeMs": 0},
            "audio": [{"index": 1}],
            "streams": [{"index": 0, "durationMs": 3000}, {"index": 1, "durationMs": 3000}],
            "durationMs": 3000,
        },
    )
    artifacts = {
        call.kwargs["artifact_type"]: call.kwargs
        for call in repo.persist_processing_artifact.call_args_list
    }
    preview = artifacts["preview_video"]
    if effects_enabled:
        effects = json.loads(
            store.resolve(artifacts["effects_manifest"]["artifact_path"]).read_bytes()
        )
        assert effects["flipIntervalsMs"] == [[0, candidate["end_ms"] - candidate["start_ms"]]]
        assert effects["audioPitchSemitones"] == 1.5
        assert preview["metadata"]["renderDecision"]["schemaVersion"] == 2
    if branding_enabled:
        assert preview["metadata"]["renderDecision"]["schemaVersion"] == 3
        assert preview["metadata"]["bannerTitle"] == "The Presenter Takes the Stage"
        assert {"branding_manifest", "branding_ass", "branding_icon"}.issubset(artifacts)
    assert preview["metadata"]["framingMode"] == "fit_blur"
    assert (
        abs(preview["metadata"]["durationMs"] - (candidate["end_ms"] - candidate["start_ms"])) < 100
    )
    assert (preview["metadata"]["width"], preview["metadata"]["height"]) == (180, 320)
    captions = store.resolve(artifacts["captions_ass"]["artifact_path"]).read_text()
    assert "excellent job" in captions and "UNSELECTED" not in captions
    assert "素晴らしい" not in captions
    assert "excelente" not in captions
    assert len(translation_requests) == 1
    assert "caption_translation" in artifacts
    output = store.resolve(preview["artifact_path"])

    async def frame(time: str) -> bytes:
        result = await run_media_command(
            [
                ffmpeg,
                "-v",
                "error",
                "-ss",
                time,
                "-i",
                str(output),
                "-frames:v",
                "1",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "-",
            ]
        )
        return result.stdout

    captioned = await frame("0.1")
    silent = await frame("1.1")

    def rgb(x, y):
        offset = (y * 180 + x) * 3
        return tuple(captioned[offset : offset + 3])

    left, right = rgb(10, 160), rgb(170, 160)
    if effects_enabled:
        left, right = right, left
    assert left[0] > 180 and left[1] < 70 and left[2] < 70
    assert right[2] > 180 and right[0] < 70 and right[1] < 70

    # Caption pixels are burned below the fitted source, then disappear for trailing footage.
    def white_pixels(data):
        return sum(min(data[i : i + 3]) > 190 for i in range(220 * 180 * 3, 310 * 180 * 3, 3))

    assert white_pixels(captioned) > white_pixels(silent) + 10
    probe = await run_media_command(
        [ffprobe, "-v", "error", "-show_streams", "-show_chapters", "-of", "json", str(output)]
    )
    assert json.loads(probe.stdout)["chapters"] == []
    assert len(json.loads(probe.stdout)["streams"]) == 2
    audio = json.loads(probe.stdout)["streams"][1]
    assert audio["sample_rate"] == "48000"
    assert audio["channels"] == 2 and audio["channel_layout"] == "stereo"
    decoded = await run_media_command(
        [ffmpeg, "-v", "error", "-i", str(output), "-vn", "-f", "f32le", "-c:a", "pcm_f32le", "-"]
    )
    samples = array.array("f", decoded.stdout)
    for channel in (samples[::2], samples[1::2]):
        assert math.sqrt(sum(sample * sample for sample in channel) / len(channel)) > 0.01
    # The fixture has dialogue only in the original 5.1 center channel.
    video = json.loads(probe.stdout)["streams"][0]
    assert video["sample_aspect_ratio"] == "1:1"


async def test_real_scene_cut_limits_trailing_footage(tmp_path: Path, ffmpeg_tools) -> None:
    ffmpeg, _ = ffmpeg_tools
    source = tmp_path / "cut.mp4"
    await run_media_command(
        [
            ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=black:s=160x90:r=30:d=1",
            "-f",
            "lavfi",
            "-i",
            "color=white:s=160x90:r=30:d=1",
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0",
            "-c:v",
            "libx264",
            str(source),
        ]
    )
    cuts = await detect_scenes(ffmpeg, source, 500, 1700, 0.3, 0, 0)
    assert cuts == [500]


@pytest.mark.parametrize("width,height", [(180, 320), (360, 640)])
@pytest.mark.parametrize("scale", [0.5, 0.63, 0.75, 1.0])
async def test_moderate_center_crop_between_legacy_crop_and_full_frame(
    tmp_path: Path, ffmpeg_tools, width: int, height: int, scale: float
) -> None:
    ffmpeg, _ = ffmpeg_tools
    captions = tmp_path / "captions.ass"
    captions.write_text(build_ass_captions([], clip_start_ms=0))
    service = RenderingService(Settings(_env_file=None, work_root=tmp_path / "work"), AsyncMock())
    # Side markers are outside the old crop, inside the new crop; outer edges
    # remain visible only with Full frame. A center marker measures subject size.
    source = (
        "color=c=green:s=320x180:r=1:d=1,"
        "drawbox=x=0:y=0:w=40:h=ih:color=red:t=fill,"
        "drawbox=x=280:y=0:w=40:h=ih:color=blue:t=fill,"
        "drawbox=x=96:y=0:w=10:h=ih:color=yellow:t=fill,"
        "drawbox=x=214:y=0:w=10:h=ih:color=magenta:t=fill,"
        "drawbox=x=154:y=0:w=12:h=ih:color=white:t=fill"
    )
    measurements = []
    for config in [
        {"framingMode": "center_crop"},
        {"framingMode": "center_crop", "centerCropScale": scale},
        {"framingMode": "fit_blur"},
    ]:
        framing = await service._build_framing(tmp_path / "unused.mp4", 0, 1000, [], config, 0)
        assert framing.get("centerCropScale") == config.get("centerCropScale")
        result = await run_media_command(
            [
                ffmpeg,
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                source,
                "-vf",
                build_video_filter(framing, captions, width=width, height=height),
                "-frames:v",
                "1",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "-",
            ]
        )
        assert len(result.stdout) == width * height * 3
        row = result.stdout[(height // 2) * width * 3 : (height // 2 + 1) * width * 3]
        pixels = list(zip(row[::3], row[1::3], row[2::3], strict=True))
        measurements.append(
            {
                "white": sum(min(p) > 210 for p in pixels),
                "yellow": sum(r > 190 and g > 190 and b < 60 for r, g, b in pixels),
                "red": sum(r > 190 and g < 60 and b < 60 for r, g, b in pixels),
            }
        )
    old, moderate, full = measurements
    assert old["yellow"] == 0 and full["yellow"] > 0
    assert (moderate["yellow"] > 0) == (scale < 1)
    assert old["red"] == moderate["red"] == 0 and full["red"] > 0
    assert old["white"] >= moderate["white"] > full["white"]
    assert abs(moderate["white"] / old["white"] - scale) < 0.1
