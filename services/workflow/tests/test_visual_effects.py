from __future__ import annotations

import os
import shutil
from uuid import uuid4

import numpy as np
import pytest

from greenlight_workflow.artifact_store import ArtifactStore
from greenlight_workflow.config import Settings
from greenlight_workflow.ingestion import SourceValidationError
from greenlight_workflow.media_process import run_media_command
from greenlight_workflow.rendering import _render_configuration, build_video_filter
from greenlight_workflow.scene_effects import (
    clip_effects,
    validate_effect_manifest,
    validate_visual_settings,
    visual_filter,
)
from greenlight_workflow.selection import _render_config


def manifest(**settings):
    return {"schemaVersion": 2, **validate_visual_settings(settings)}


def test_visual_settings_are_new_run_only_and_default_to_off(tmp_path):
    settings = Settings(_env_file=None)
    section = {
        "overlayColor": "#ab1234",
        "overlayOpacity": 20,
        "colorFilter": "cool",
        "colorFilterStrength": 65,
    }
    for policy in [None, 1]:
        configuration = {"rendering": section, "effectsPolicyVersion": policy}
        legacy = _render_config(configuration, settings)
        assert "overlayColor" not in legacy
        assert "colorFilter" not in legacy
    current = _render_config({"rendering": section, "effectsPolicyVersion": 2}, settings)
    assert current["overlayColor"] == "#AB1234"
    assert current["overlayOpacity"] == 20
    assert _render_configuration(current)["colorFilter"] == "cool"
    empty = _render_config({"effectsPolicyVersion": 2}, settings)
    assert empty["overlayOpacity"] == 0 and empty["colorFilter"] == "none"
    assert visual_filter(manifest()) == ""
    assert visual_filter({"schemaVersion": 1}) == ""
    assert visual_filter(manifest(colorFilter="warm", colorFilterStrength=0)) == ""

    effects = clip_effects(
        ArtifactStore(tmp_path),
        run_id=uuid4(),
        start_ms=1000,
        end_ms=4000,
        probability=0,
        pitch=0,
        scenes=None,
        video_start_ms=0,
        video_end_ms=5000,
        visual_settings=current,
    )
    assert effects["schemaVersion"] == 2
    assert validate_effect_manifest(effects) == effects
    assert effects["sourcePlan"] is None  # Visual styling needs no source scan.
    for bad in [
        {"colorFilter": "inject,negate"},
        {"overlayColor": "#ffffff:enable=1"},
        {"overlayOpacity": 51},
        {"colorFilterStrength": 1.5},
    ]:
        with pytest.raises(SourceValidationError):
            validate_effect_manifest({**effects, **bad})
    del effects["overlayColor"]
    with pytest.raises(SourceValidationError):
        validate_effect_manifest(effects)


@pytest.mark.parametrize(
    "framing",
    [
        {"mode": "fit_blur"},
        {"mode": "center_crop"},
        {"mode": "center_crop", "centerCropScale": 0.75},
        {"mode": "single_face_tracking", "samples": [{"timeMs": 0, "centerX": 0.6}]},
    ],
)
def test_style_order_and_disabled_effects_preserve_legacy_filters(tmp_path, framing):
    caption = tmp_path / "captions.ass"
    base = build_video_filter(framing, caption, width=180, height=320)
    assert (
        build_video_filter(framing, caption, width=180, height=320, visual_effects=manifest())
        == base
    )
    styled = build_video_filter(
        framing,
        caption,
        width=180,
        height=320,
        flip_intervals_ms=[[0, 1000]],
        visual_effects=manifest(colorFilter="warm", overlayColor="#123456", overlayOpacity=15),
    )
    assert styled.index("hflip=") < styled.index("colorchannelmixer=")
    assert styled.index("colorchannelmixer=") < styled.index("drawbox=")
    assert styled.index("drawbox=") < styled.index("ass=")


@pytest.fixture
def native_ffmpeg():
    binary = os.environ.get("TEST_FFMPEG_PATH") or shutil.which("ffmpeg")
    if not binary:
        pytest.skip("FFmpeg required for synthetic color fixtures")
    return binary


async def pixels(ffmpeg, settings, color="0x808080"):
    filters = visual_filter(manifest(**settings)).rstrip(",") or "null"
    result = await run_media_command(
        [
            ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=c={color}:s=54x96:r=10:d=1",
            "-vf",
            filters,
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "-",
        ]
    )
    # Exactly one second, 10 frames, unchanged 9:16 dimensions.
    assert len(result.stdout) == 10 * 54 * 96 * 3
    return np.frombuffer(result.stdout, dtype=np.uint8).reshape(10, 96, 54, 3)


async def test_overlay_blends_color_without_replacing_footage(native_ffmpeg):
    original = await pixels(native_ffmpeg, {})
    off = await pixels(native_ffmpeg, {"overlayColor": "#FF0000", "overlayOpacity": 0})
    assert np.array_equal(original, off)
    tinted = await pixels(native_ffmpeg, {"overlayColor": "#FF0000", "overlayOpacity": 50})
    expected = original[0, 0, 0].astype(float) * 0.5 + np.array([255, 0, 0]) * 0.5
    assert np.max(np.abs(tinted[0, 0, 0].astype(float) - expected)) < 5


@pytest.mark.parametrize("preset", ["warm", "cool", "vivid", "monochrome"])
async def test_color_filter_strength_and_output(native_ffmpeg, preset):
    original = await pixels(native_ffmpeg, {}, color="0x804020")
    off = await pixels(
        native_ffmpeg, {"colorFilter": preset, "colorFilterStrength": 0}, color="0x804020"
    )
    assert np.array_equal(off, original)
    styled = await pixels(native_ffmpeg, {"colorFilter": preset}, color="0x804020")
    assert not np.array_equal(styled, original)
    red, green, blue = styled[0, 0, 0].astype(int)
    if preset == "warm":
        assert red > original[0, 0, 0, 0] and blue < original[0, 0, 0, 2]
    elif preset == "cool":
        assert red < original[0, 0, 0, 0] and blue > original[0, 0, 0, 2]
    elif preset == "monochrome":
        assert max(red, green, blue) - min(red, green, blue) < 3
    else:
        assert red - blue > int(original[0, 0, 0, 0]) - int(original[0, 0, 0, 2])


@pytest.mark.parametrize(
    "framing",
    [
        {"mode": "fit_blur"},
        {"mode": "center_crop", "centerCropScale": 0.75},
        {"mode": "center_crop"},
        {"mode": "single_face_tracking", "samples": [{"timeMs": 0, "centerX": 0.6}]},
    ],
)
async def test_composited_effects_keep_dimensions_frames_and_timing(
    native_ffmpeg, tmp_path, framing
):
    styled = build_video_filter(
        framing,
        tmp_path / "captions.ass",
        width=180,
        height=320,
        flip_intervals_ms=[[0, 500]],
        visual_effects=manifest(colorFilter="cool", overlayColor="#123456", overlayOpacity=20),
    )
    # This fixture checks compositing without requiring a libass build of FFmpeg.
    # Caption ordering is checked above; caption rendering has its own libass fixtures.
    without_captions = styled.rsplit(",ass=", 1)[0]
    result = await run_media_command(
        [
            native_ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=160x90:r=10:d=1",
            "-vf",
            without_captions,
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "-",
        ]
    )
    assert len(result.stdout) == 10 * 180 * 320 * 3
