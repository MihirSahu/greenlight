from __future__ import annotations

import array
import json
import os
import shutil
from uuid import UUID, uuid4

import numpy as np
import pytest

from greenlight_workflow import scene_effects as effects_module
from greenlight_workflow.artifact_store import ArtifactStore, canonical_json, sha256_bytes
from greenlight_workflow.config import Settings
from greenlight_workflow.ingestion import SourceValidationError
from greenlight_workflow.media_process import run_media_command
from greenlight_workflow.rendering import build_ass_captions, build_video_filter
from greenlight_workflow.scene_effects import (
    SourceSceneMap,
    build_audio_filter,
    clip_effects,
    scene_is_flipped,
    source_scene_map,
    validate_effect_manifest,
)
from greenlight_workflow.selection import _render_config


def test_old_runs_ignore_effect_settings_until_the_run_policy_is_stamped() -> None:
    settings = Settings(_env_file=None)
    configuration = {"rendering": {"sceneFlipProbability": 80, "audioPitchSemitones": 1.5}}
    legacy = _render_config(configuration, settings)
    assert "effectsPolicyVersion" not in legacy
    assert "audioPitchSemitones" not in legacy
    current = _render_config({**configuration, "effectsPolicyVersion": 1}, settings)
    assert current["sceneFlipProbability"] == 80
    assert current["audioPitchSemitones"] == 1.5


def test_scene_choices_are_seeded_once_and_shared_by_overlapping_clips(tmp_path) -> None:
    store = ArtifactStore(tmp_path)
    run_id = UUID("00000000-0000-0000-0000-000000000123")
    assert all(not scene_is_flipped(run_id, cut, 0) for cut in range(1000))
    assert all(scene_is_flipped(run_id, cut, 100) for cut in range(1000))
    assert 400 < sum(scene_is_flipped(run_id, cut, 50) for cut in range(1000)) < 600
    cuts = SourceSceneMap(list(range(1000, 10_000, 1000)), "cache", "a" * 64)

    def decision(start, end, seed=run_id):
        return clip_effects(
            store,
            run_id=seed,
            start_ms=start,
            end_ms=end,
            probability=50,
            pitch=-1.5,
            scenes=cuts,
            video_start_ms=0,
            video_end_ms=10_000,
        )

    first, second = decision(500, 6500), decision(2500, 8500)
    assert decision(500, 6500) == first
    assert first["sourcePlan"] == second["sourcePlan"]
    assert len(list((tmp_path / "runs" / str(run_id) / "scene-effects").glob("*.json"))) == 1
    for time in range(2500, 6500, 10):

        def flipped(manifest, time=time):
            relative = time - manifest["startMs"]
            return any(a <= relative < b for a, b in manifest["flipIntervalsMs"])

        assert flipped(first) == flipped(second)
    assert decision(500, 6500, uuid4())["sourcePlan"] != first["sourcePlan"]
    assert validate_effect_manifest(first) == first
    with pytest.raises(SourceValidationError, match="effects manifest"):
        validate_effect_manifest({**first, "flipIntervalsMs": [[0, 99999]]})
    with pytest.raises(SourceValidationError, match="effects manifest"):
        validate_effect_manifest({**first, "audioPitchSemitones": 0.1})


async def test_source_scan_cache_reuse_and_identity_validation(tmp_path, monkeypatch) -> None:
    scans = []
    (tmp_path / "source").write_bytes(b"fixture")

    async def scan(*args, **kwargs):
        scans.append((args, kwargs))
        return [1000, 2000]

    monkeypatch.setattr(effects_module, "detect_scenes", scan)
    store = ArtifactStore(tmp_path)
    options = dict(
        source_checksum="a" * 64,
        video_stream_index=2,
        video_start_ms=500,
        video_end_ms=4000,
        threshold=0.3,
    )

    async def load(**overrides):
        return await source_scene_map(
            store, "ffmpeg", tmp_path / "source", **{**options, **overrides}
        )

    first = await load()
    assert first.boundaries_ms == [1500, 2500]
    assert (await load()) == first
    assert len(scans) == 1
    assert scans[0][1] == {"analysis_width": 640}
    for overrides in [
        {"threshold": 0.4},
        {"source_checksum": "b" * 64},
        {"video_stream_index": 3},
        {"video_end_ms": 5000},
    ]:
        assert (await load(**overrides)).path != first.path
    assert len(scans) == 5
    monkeypatch.setattr(effects_module, "SCENE_DETECTOR_VERSION", 2)
    assert (await load()).path != first.path
    assert len(scans) == 6


async def test_invalid_cache_payload_cannot_supply_scene_boundaries(tmp_path, monkeypatch) -> None:
    calls = 0
    (tmp_path / "source").write_bytes(b"fixture")

    async def scan(*args, **kwargs):
        nonlocal calls
        calls += 1
        return [1000]

    monkeypatch.setattr(effects_module, "detect_scenes", scan)
    store = ArtifactStore(tmp_path)
    kwargs = dict(
        source_checksum="c" * 64,
        video_stream_index=0,
        video_start_ms=0,
        video_end_ms=3000,
        threshold=0.3,
    )
    first = await source_scene_map(store, "ffmpeg", tmp_path / "source", **kwargs)
    path = store.resolve(first.path)
    entry = json.loads(path.read_bytes())
    path.unlink()
    entry["boundariesMs"] = [99999]
    bad = canonical_json(entry)
    path.with_name(sha256_bytes(bad) + ".json").write_bytes(bad)
    repaired = await source_scene_map(store, "ffmpeg", tmp_path / "source", **kwargs)
    assert repaired.boundaries_ms == [1000]
    assert calls == 2


async def test_source_changes_during_scan_cannot_poison_the_cache(tmp_path, monkeypatch) -> None:
    source = tmp_path / "source"
    source.write_bytes(b"original")
    store = ArtifactStore(tmp_path / "work")

    async def scan(*args, **kwargs):
        source.write_bytes(b"different source data")
        return [1000]

    monkeypatch.setattr(effects_module, "detect_scenes", scan)
    with pytest.raises(SourceValidationError, match="changed during scene analysis"):
        await source_scene_map(
            store,
            "ffmpeg",
            source,
            source_checksum="a" * 64,
            video_stream_index=0,
            video_start_ms=0,
            video_end_ms=3000,
            threshold=0.3,
        )
    assert not list(store.root.rglob("*.json"))


def test_filter_order_and_zero_defaults(tmp_path) -> None:
    caption_path = tmp_path / "captions.ass"
    for framing in [
        {"mode": "fit_blur"},
        {"mode": "center_crop"},
        {"mode": "center_crop", "centerCropScale": 0.75},
        {"mode": "single_face_tracking", "samples": [{"timeMs": 0, "centerX": 0.6}]},
    ]:
        plain = build_video_filter(framing, caption_path, width=360, height=640)
        flipped = build_video_filter(
            framing,
            caption_path,
            width=360,
            height=640,
            flip_intervals_ms=[[0, 1000], [2000, 3000]],
        )
        assert "hflip" not in plain
        assert flipped.index("hflip=") < flipped.index("ass=")
        assert "gte(t,0.000)*lt(t,1.000)+gte(t,2.000)*lt(t,3.000)" in flipped
    assert build_audio_filter(0) == "loudnorm=I=-16:TP=-1.5:LRA=11"
    assert build_audio_filter(3).startswith(
        "rubberband=tempo=1:pitch=1.189207115003:pitchq=consistency:window=long,"
    )


@pytest.fixture
async def ffmpeg() -> str:
    binary = os.environ.get("TEST_FFMPEG_PATH") or shutil.which("ffmpeg")
    if not binary:
        pytest.skip("FFmpeg required")
    result = await run_media_command([binary, "-hide_banner", "-filters"])
    if b"rubberband" not in result.stdout or b" ass " not in result.stdout:
        pytest.skip("Synthetic effects tests require FFmpeg with libass and rubberband")
    return binary


@pytest.mark.parametrize("pitch", [-3, 0, 3])
async def test_pitch_shifts_stereo_tones_without_changing_duration(ffmpeg, pitch) -> None:
    result = await run_media_command(
        [
            ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "aevalsrc=0.1*sin(2*PI*440*t)*between(t\\,0.5\\,2.5)|"
            "0.1*sin(2*PI*660*t)*between(t\\,0.5\\,2.5):s=48000:d=3",
            "-af",
            build_audio_filter(pitch),
            "-ar",
            "48000",
            "-ac",
            "2",
            "-f",
            "f32le",
            "-",
        ]
    )
    samples = array.array("f", result.stdout)
    assert abs(len(samples) / 2 / 48000 - 3) < 0.05
    envelope = np.abs(np.asarray(samples[::2]))
    active = np.flatnonzero(envelope > envelope.max() * 0.15)
    assert abs(active[0] / 48000 - 0.5) < 0.06
    assert abs(active[-1] / 48000 - 2.5) < 0.06
    # Check both channels: music/effects are shifted along with speech.
    for channel, frequency in enumerate([440, 660]):
        window = samples[48000 * 2 + channel : 48000 * 4 : 2]
        spectrum = np.abs(np.fft.rfft(np.asarray(window) * np.hanning(len(window))))
        peak_hz = int(np.argmax(spectrum)) * 48000 / len(window)
        assert abs(peak_hz - frequency * 2 ** (pitch / 12)) < 2


async def test_scene_cut_flips_switch_at_boundary_and_captions_are_not_mirrored(
    tmp_path,
    ffmpeg,
) -> None:
    source = tmp_path / "shots.mkv"
    await run_media_command(
        [
            ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=160x90:r=20:d=1,drawbox=x=0:y=0:w=40:h=ih:color=blue:t=fill",
            "-f",
            "lavfi",
            "-i",
            "color=c=white:s=160x90:r=20:d=1,drawbox=x=0:y=0:w=40:h=ih:color=blue:t=fill",
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0[v]",
            "-map",
            "[v]",
            "-c:v",
            "ffv1",
            str(source),
        ]
    )
    scenes = await source_scene_map(
        ArtifactStore(tmp_path / "w"),
        ffmpeg,
        source,
        source_checksum="test-fixture",
        video_stream_index=0,
        video_start_ms=0,
        video_end_ms=2000,
        threshold=0.1,
    )
    assert scenes.boundaries_ms == [1000]
    captions = tmp_path / "captions.ass"
    captions.write_text(
        build_ass_captions(
            [
                {"text": "Readable English", "startMs": 0, "endMs": 2000},
            ],
            clip_start_ms=0,
        )
    )
    empty = tmp_path / "empty.ass"
    empty.write_text(build_ass_captions([], clip_start_ms=0))

    async def frames(path, intervals):
        filters = build_video_filter(
            {"mode": "fit_blur"}, path, width=180, height=320, flip_intervals_ms=intervals
        )
        result = await run_media_command(
            [
                ffmpeg,
                "-v",
                "error",
                "-i",
                str(source),
                "-vf",
                filters,
                "-pix_fmt",
                "rgb24",
                "-f",
                "rawvideo",
                "-",
            ]
        )
        return result.stdout

    raw = await frames(empty, [[0, 1000]])
    stride = 180 * 320 * 3
    assert len(raw) == 40 * stride  # 9:16, two seconds, all frames preserved.

    def pixel(frame, x, y):
        offset = frame * stride + (y * 180 + x) * 3
        return raw[offset : offset + 3]

    assert pixel(10, 165, 160)[2] > 200  # First scene: blue edge is flipped right.
    assert pixel(30, 15, 160)[2] > 200  # Second scene: blue edge remains left.
    # Non-frame-aligned seeking must not shift the flip into the next shot:
    # source frame at 1.000s is frame 12 after seeking to 0.375s (first frame 0.400s).
    seek_filter = build_video_filter(
        {"mode": "fit_blur"},
        empty,
        width=180,
        height=320,
        flip_intervals_ms=[[0, 625]],
    )
    at_cut = await run_media_command(
        [
            ffmpeg,
            "-v",
            "error",
            "-ss",
            "0.375",
            "-i",
            str(source),
            "-vf",
            seek_filter + ",select='eq(n,12)'",
            "-frames:v",
            "1",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "-",
        ]
    )
    offset = (160 * 180 + 15) * 3
    assert at_cut.stdout[offset + 2] > 200  # Blue stays left in the unflipped shot.
    with_captions = await frames(captions, [[0, 1000]])
    normal_captions = await frames(captions, [])
    # The lower caption region lies on a solid background here. It is identical
    # with and without flipping, proving text is composited after the effect.
    row = 270 * 180 * 3
    tail = 310 * 180 * 3
    caption_pixels = with_captions[row:tail]
    assert caption_pixels == normal_captions[row:tail]
    assert caption_pixels != raw[row:tail]
