from __future__ import annotations

import json
import os
import re
import shutil
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import numpy as np
import pytest
from pydantic import SecretStr

from greenlight_workflow.artifact_store import ArtifactStore, canonical_json, sha256_bytes
from greenlight_workflow.config import Settings
from greenlight_workflow.ingestion import SourceValidationError
from greenlight_workflow.media_process import run_media_command
from greenlight_workflow.rendering import RenderingService, build_video_filter
from greenlight_workflow.scene_metadata import SceneMetadataError, SceneMetadataService
from greenlight_workflow.selection import _render_config
from greenlight_workflow.video_branding import (
    CHERRY_ICON,
    WATERMARK_LAYOUT_VERSION,
    banner_font_size,
    branding_ass,
    validate_branding,
)

LONG_TITLE = "A Soul Bound to Armor Reveals a Forbidden Human Transmutation"
SHORT_TITLE = "The Secret of the Soul-Bound Armor"


def branding(banner=True, watermark=True):
    return {
        "schemaVersion": 1,
        "watermarkLayoutVersion": WATERMARK_LAYOUT_VERSION,
        "titleBannerEnabled": banner,
        "cherbiWatermarkEnabled": watermark,
        "bannerTitle": SHORT_TITLE if banner else None,
        "iconChecksum": sha256_bytes(CHERRY_ICON.read_bytes()) if watermark else None,
    }


def service(tmp_path, respond):
    return SceneMetadataService(
        Settings(_env_file=None, work_root=tmp_path, openai_api_key=SecretStr("test-only")),
        transport=httpx.MockTransport(respond),
    )


async def test_compact_titles_skip_ai_and_long_titles_cache_with_frozen_model(tmp_path):
    calls = []

    def respond(request):
        calls.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "output": [
                    {
                        "content": [
                            {"type": "output_text", "text": json.dumps({"title": SHORT_TITLE})}
                        ]
                    }
                ],
            },
        )

    metadata = service(tmp_path, respond)
    assert await metadata.banner_title("The Armor's Secret", model="frozen") == "The Armor's Secret"
    assert calls == []
    assert await metadata.banner_title(LONG_TITLE, model="frozen") == SHORT_TITLE
    assert await service(tmp_path, respond).banner_title(LONG_TITLE, model="frozen") == SHORT_TITLE
    assert len(calls) == 1 and calls[0]["model"] == "frozen"
    assert LONG_TITLE in calls[0]["input"][1]["content"]
    assert calls[0]["store"] is False
    await metadata.banner_title(LONG_TITLE, model="changed")
    assert len(calls) == 2


@pytest.mark.parametrize(
    "result",
    ["x" * 49, "one two three four five six seven eight nine", r"{\pos(1,1)}Injected", "秘密", ""],
)
async def test_invalid_banner_response_is_not_cached(tmp_path, result):
    metadata = service(
        tmp_path,
        lambda _: httpx.Response(
            200,
            json={
                "status": "completed",
                "output": [
                    {"content": [{"type": "output_text", "text": json.dumps({"title": result})}]}
                ],
            },
        ),
    )
    with pytest.raises(SceneMetadataError):
        await metadata.banner_title(LONG_TITLE, model="frozen")
    assert list(tmp_path.rglob("*.json")) == []


async def test_banner_provider_errors_remain_retryable_and_hide_private_details(tmp_path):
    for code, requires_action in [(429, False), (500, False), (401, True)]:
        metadata = service(
            tmp_path, lambda _, status=code: httpx.Response(status, text="private-detail")
        )
        with pytest.raises(SceneMetadataError) as caught:
            await metadata.banner_title(LONG_TITLE, model="frozen")
        assert caught.value.requires_user_action == requires_action
        assert "private-detail" not in str(caught.value)


def test_branding_is_new_run_only_and_defaults_off():
    settings = Settings(_env_file=None)
    selected = {"titleBannerEnabled": True, "cherbiWatermarkEnabled": True}
    assert "titleBannerEnabled" not in _render_config({"rendering": selected}, settings)
    assert _render_config({"brandingPolicyVersion": 1}, settings)["titleBannerEnabled"] is False
    config = _render_config({"brandingPolicyVersion": 1, "rendering": selected}, settings)
    assert all(config[key] for key in selected)
    with pytest.raises(SourceValidationError):
        _render_config(
            {"brandingPolicyVersion": 1, "rendering": {"titleBannerEnabled": "true"}}, settings
        )


def test_title_fits_and_ass_contains_full_duration_and_outlined_watermark():
    short_size, long_size = banner_font_size("Armor Secret"), banner_font_size(SHORT_TITLE)
    assert 20 <= long_size < short_size <= 72
    ass = branding_ass(branding(), 45300)
    assert "0:00:45.30" in ass
    assert SHORT_TITLE in ass and "Cherbi" in ass
    assert "pos(540,120)" in ass and "pos(948,1880)" in ass
    assert r"\fs" in ass
    with pytest.raises(SourceValidationError):
        validate_branding({**branding(), "iconChecksum": "changed"})
    # Approved previews retain the recorded layout when rendered for publication.
    legacy = branding()
    legacy.pop("watermarkLayoutVersion")
    assert "pos(928,1780)" in branding_ass(legacy, 45300)


@pytest.mark.parametrize("mode", ["center_crop", "fit_blur", "single_face_tracking"])
@pytest.mark.parametrize(
    "banner,watermark", [(False, False), (True, False), (False, True), (True, True)]
)
async def test_synthetic_branding_keeps_dimensions_duration_and_reserved_header(
    tmp_path, mode, banner, watermark
):
    ffmpeg = os.environ.get("TEST_FFMPEG_PATH") or shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg required")
    ass = tmp_path / "branding.ass"
    ass.write_text(branding_ass(branding(banner, watermark), 1000))
    caption = tmp_path / "caption.ass"
    caption.write_text("[Script Info]\nScriptType: v4.00+\n")
    filters = build_video_filter(
        {"mode": mode, "samples": []},
        caption,
        width=180,
        height=320,
        branding=branding(banner, watermark),
        branding_path=ass,
        icon_path=CHERRY_ICON,
    )
    if not banner and not watermark:
        assert filters == build_video_filter(
            {"mode": mode, "samples": []}, caption, width=180, height=320
        )
    # Always exercise compositing, even on native builds without libass. A separate
    # integration test below exercises actual caption/branding glyph rendering.
    filters = re.sub(r",ass=filename='[^']*'", "", filters)
    result = await run_media_command(
        [
            ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=160x90:r=10:d=1",
            "-vf",
            filters,
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "-",
        ]
    )
    pixels = np.frombuffer(result.stdout, dtype=np.uint8).reshape(-1, 320, 180, 3)
    assert len(pixels) == 10
    if banner:
        assert pixels[0, 10, 90].max() < 5  # Reserved black header.
        assert pixels[0, 39, 90, 0] > 150  # Red underline.
        assert pixels[0, 100, 90, 2] > 150  # Original footage remains below it.
    if watermark:
        corner = pixels[0, 298:315, 160:176]
        assert corner[:, :, 0].max() > 150  # Pink icon, alpha preserved.
        assert pixels[-1, 298:315, 160:176, 0].max() > 150  # Persists to last frame.


async def test_native_ass_renders_title_and_watermark_text(tmp_path):
    ffmpeg = os.environ.get("TEST_FFMPEG_PATH") or shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg required")
    available = await run_media_command([ffmpeg, "-hide_banner", "-filters"])
    if b" ass " not in available.stdout:
        pytest.skip("FFmpeg must include libass for native text rendering")
    ass = tmp_path / "brand.ass"
    ass.write_text(branding_ass(branding(), 1000))
    # The text sidecar alone on black makes visible glyphs easy to verify.
    result = await run_media_command(
        [
            ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=360x640:r=1:d=1",
            "-vf",
            f"ass=filename='{ass}'",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "-",
        ]
    )
    pixels = np.frombuffer(result.stdout, dtype=np.uint8).reshape(640, 360, 3)
    assert pixels[20:65].max() > 200
    assert pixels[600:635, 180:320].max() > 200


async def test_reviewed_branding_sidecars_are_verified_and_loaded(tmp_path):
    store = ArtifactStore(tmp_path)
    logo = CHERRY_ICON.read_bytes()
    values = {
        "scene_manifest": canonical_json({"schemaVersion": 1, "boundariesMs": []}),
        "framing_manifest": canonical_json({"schemaVersion": 1, "mode": "fit_blur", "samples": []}),
        "captions_ass": b"Style: LowerThird\n[Events]\n",
        "branding_manifest": canonical_json(branding()),
        "branding_ass": branding_ass(branding(), 1000).encode(),
        "branding_icon": logo,
    }
    references, artifacts = {}, {}
    for name, content in values.items():
        path, checksum = store.write_content_addressed(tmp_path / name, content, ".bin")
        ident = uuid4()
        references[name] = {
            "artifactId": str(ident),
            "path": store.relative(path),
            "checksum": checksum,
        }
        artifacts[ident] = {
            "path": store.relative(path),
            "checksum": checksum,
            "configuration_hash": "frozen",
        }
    path, checksum = store.write_content_addressed(tmp_path / "preview", b"preview", ".mp4")
    preview = {
        "id": uuid4(),
        "path": store.relative(path),
        "checksum": checksum,
        "configuration_hash": "frozen",
        "metadata": {"renderDecision": {"schemaVersion": 3, "artifacts": references}},
    }
    repository = AsyncMock()
    repository.get_candidate_artifact.side_effect = lambda *args: artifacts.get(args[2])
    renderer = RenderingService(Settings(_env_file=None, work_root=tmp_path), cast(Any, repository))
    decision = await renderer._load_reviewed_render_decision(uuid4(), uuid4(), preview=preview)
    assert decision.branding == branding()
    assert decision.icon_path.read_bytes() == logo
    assert decision.branding_path.read_text() == branding_ass(branding(), 1000)
    decision.icon_path.write_bytes(b"corrupt")
    with pytest.raises(SourceValidationError, match="checksum"):
        await renderer._load_reviewed_render_decision(uuid4(), uuid4(), preview=preview)


def test_branding_settings_validate_and_preserve_snapshots():
    from greenlight_workflow.runtime import InvalidWorkflowConfigurationError, WorkflowRuntime

    runtime = WorkflowRuntime(Settings(_env_file=None))
    snapshot = {"rendering": {"titleBannerEnabled": True, "cherbiWatermarkEnabled": True}}
    effective = runtime.validate_configuration(snapshot)
    snapshot["rendering"]["titleBannerEnabled"] = False
    assert effective["rendering"]["titleBannerEnabled"] is True
    assert effective["rendering"]["cherbiWatermarkEnabled"] is True
    for key in ("titleBannerEnabled", "cherbiWatermarkEnabled"):
        for value in (1, "true", None):
            with pytest.raises(InvalidWorkflowConfigurationError):
                runtime.validate_configuration({"rendering": {key: value}})
