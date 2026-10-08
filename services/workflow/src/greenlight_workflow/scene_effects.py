"""Run-scoped effects. Called by analysis/render execution, never by scanning or settings."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from .artifact_store import (
    ArtifactPathError,
    ArtifactStore,
    canonical_json,
    configuration_hash,
    sha256_bytes,
)
from .ingestion import SourceValidationError, stat_file
from .logging import get_logger
from .scene_detection import detect_scenes

SCENE_DETECTOR_VERSION = 1
SCENE_ANALYSIS_WIDTH = 640
EFFECTS_SCHEMA_VERSION = 1
VISUAL_EFFECTS_SCHEMA_VERSION = 2
COLOR_FILTERS = {"none", "warm", "cool", "vivid", "monochrome"}


def validate_visual_settings(value: Mapping[str, Any]) -> dict[str, Any]:
    color = value.get("overlayColor", "#000000")
    opacity = value.get("overlayOpacity", 0)
    preset = value.get("colorFilter", "none")
    strength = value.get("colorFilterStrength", 100)
    if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        raise ValueError("Overlay color must be a six-digit hex color")
    for name, number, maximum in (
        ("Overlay opacity", opacity, 50),
        ("Color filter strength", strength, 100),
    ):
        if isinstance(number, bool) or not isinstance(number, int) or not 0 <= number <= maximum:
            raise ValueError(f"{name} must be an integer between 0 and {maximum}%")
    if not isinstance(preset, str) or preset not in COLOR_FILTERS:
        raise ValueError("Color filter must be none, warm, cool, vivid, or monochrome")
    return {
        "overlayColor": color.upper(),
        "overlayOpacity": opacity,
        "colorFilter": preset,
        "colorFilterStrength": strength,
    }


def validate_effect_settings(value: Mapping[str, Any]) -> tuple[int, float]:
    probability = value.get("sceneFlipProbability", 0)
    pitch = value.get("audioPitchSemitones", 0)
    if (
        isinstance(probability, bool)
        or not isinstance(probability, int)
        or not 0 <= probability <= 100
    ):
        raise ValueError("Scene flip probability must be an integer between 0% and 100%")
    if (
        isinstance(pitch, bool)
        or not isinstance(pitch, (int, float))
        or not math.isfinite(pitch)
        or not -3 <= pitch <= 3
        or pitch * 2 != round(pitch * 2)
    ):
        raise ValueError("Audio pitch must be between -3 and +3 semitones in steps of 0.5")
    return probability, float(pitch)


@dataclass(frozen=True)
class SourceSceneMap:
    boundaries_ms: list[int]  # Absolute source timeline; excludes source start/end.
    path: str
    checksum: str


async def source_scene_map(
    store: ArtifactStore,
    ffmpeg_path: str,
    source_path: Path,
    *,
    source_checksum: str,
    video_stream_index: int,
    video_start_ms: int,
    video_end_ms: int,
    threshold: float,
) -> SourceSceneMap:
    """One reduced-resolution source scan, shared across candidates and compatible runs.

    The caller validates the source's registered hash before consulting this cache.
    A changed detector, threshold, stream or timeline cannot reuse incompatible cuts.
    """
    identity = {
        "detectorVersion": SCENE_DETECTOR_VERSION,
        "analysisWidth": SCENE_ANALYSIS_WIDTH,
        "sourceChecksum": source_checksum,
        "videoStreamIndex": video_stream_index,
        "videoStartMs": video_start_ms,
        "videoEndMs": video_end_ms,
        "threshold": threshold,
    }
    directory = store.root / "source-scenes" / configuration_hash(identity)
    store.prepare(directory / ".check")
    for path in sorted(directory.glob("*.json")):
        if path.is_symlink():
            raise ArtifactPathError("Scene cache cannot contain symbolic links")
        content = path.read_bytes()
        if sha256_bytes(content) != path.stem:
            continue
        try:
            entry = json.loads(content)
            cuts = entry["boundariesMs"]
            if entry["request"] != identity or not isinstance(cuts, list):
                continue
            if not all(
                isinstance(cut, int)
                and not isinstance(cut, bool)
                and video_start_ms < cut < video_end_ms
                for cut in cuts
            ) or cuts != sorted(set(cuts)):
                continue
            return SourceSceneMap(cuts, store.relative(path), path.stem)
        except (KeyError, ValueError, TypeError):
            continue
    log = get_logger().bind(component="source_scene_analysis", source_checksum=source_checksum)
    log.info(
        "source_scene_scan_started",
        analysis_width=SCENE_ANALYSIS_WIDTH,
        duration_ms=video_end_ms - video_start_ms,
    )
    before = stat_file(source_path)
    cuts = await detect_scenes(
        ffmpeg_path,
        source_path,
        video_start_ms,
        video_end_ms,
        threshold,
        video_stream_index,
        video_start_ms,
        analysis_width=SCENE_ANALYSIS_WIDTH,
    )
    after = stat_file(source_path)
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise SourceValidationError("The source changed during scene analysis")
    absolute = [video_start_ms + cut for cut in cuts]
    path, checksum = store.write_content_addressed(
        directory, canonical_json({"request": identity, "boundariesMs": absolute}), ".json"
    )
    log.info("source_scene_scan_completed", scene_cut_count=len(absolute))
    return SourceSceneMap(absolute, store.relative(path), checksum)


def scene_is_flipped(run_id: UUID, scene_start_ms: int, probability: int) -> bool:
    # Run UUID is the durable random seed. Retries never reroll a scene.
    digest = sha256_bytes(canonical_json([str(run_id), scene_start_ms, EFFECTS_SCHEMA_VERSION]))
    return int(digest[:16], 16) * 100 < probability * 2**64


def clip_effects(
    store: ArtifactStore,
    *,
    run_id: UUID,
    start_ms: int,
    end_ms: int,
    probability: int,
    pitch: float,
    scenes: SourceSceneMap | None,
    video_start_ms: int,
    video_end_ms: int,
    visual_settings: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    intervals: list[list[int]] = []
    plan_reference = None
    if probability:
        if scenes is None:
            raise SourceValidationError("Scene flipping requires a validated source scene map")
        boundaries = [video_start_ms, *scenes.boundaries_ms, video_end_ms]
        decisions = [scene_is_flipped(run_id, cut, probability) for cut in boundaries[:-1]]
        plan_path, checksum = store.write_content_addressed(
            store.root / "runs" / str(run_id) / "scene-effects",
            canonical_json(
                {
                    "schemaVersion": EFFECTS_SCHEMA_VERSION,
                    "runSeed": str(run_id),
                    "probability": probability,
                    "sourceSceneChecksum": scenes.checksum,
                    "boundariesMs": boundaries,
                    "flipped": decisions,
                }
            ),
            ".json",
        )
        plan_reference = {"path": store.relative(plan_path), "checksum": checksum}
        for left, right, flipped in zip(boundaries, boundaries[1:], decisions, strict=False):
            left, right = max(start_ms, left), min(end_ms, right)
            if flipped and left < right:
                # Merge adjacent flipped shots to keep FFmpeg expressions short.
                if intervals and intervals[-1][1] == left - start_ms:
                    intervals[-1][1] = right - start_ms
                else:
                    intervals.append([left - start_ms, right - start_ms])
    return {
        "schemaVersion": (
            VISUAL_EFFECTS_SCHEMA_VERSION if visual_settings is not None else EFFECTS_SCHEMA_VERSION
        ),
        "startMs": start_ms,
        "endMs": end_ms,
        "sceneFlipProbability": probability,
        "audioPitchSemitones": pitch,
        "flipIntervalsMs": intervals,
        "sourcePlan": plan_reference,
        **(validate_visual_settings(visual_settings) if visual_settings is not None else {}),
    }


def validate_effect_manifest(value: Mapping[str, Any]) -> dict[str, Any]:
    try:
        validate_effect_settings(value)
        start, end = value["startMs"], value["endMs"]
        if (
            value["schemaVersion"] not in {EFFECTS_SCHEMA_VERSION, VISUAL_EFFECTS_SCHEMA_VERSION}
            or not isinstance(start, int)
            or isinstance(start, bool)
            or not isinstance(end, int)
            or isinstance(end, bool)
            or end <= start
        ):
            raise ValueError("Invalid effects interval")
        if value["schemaVersion"] == VISUAL_EFFECTS_SCHEMA_VERSION:
            keys = {"overlayColor", "overlayOpacity", "colorFilter", "colorFilterStrength"}
            if not keys.issubset(value):
                raise ValueError("Incomplete visual effects")
            validate_visual_settings(value)
        previous = 0
        intervals = value["flipIntervalsMs"]
        if not isinstance(intervals, list):
            raise ValueError("Invalid flip intervals")
        for interval in intervals:
            if not isinstance(interval, list) or len(interval) != 2:
                raise ValueError("Invalid flip interval")
            left, right = interval
            if (
                not all(isinstance(n, int) and not isinstance(n, bool) for n in interval)
                or not previous <= left < right <= end - start
            ):
                raise ValueError("Invalid flip bounds")
            previous = right
        return dict(value)
    except (KeyError, TypeError, ValueError) as error:
        raise SourceValidationError("The reviewed effects manifest is invalid") from error


def flip_filter(intervals: list[list[int]]) -> str:
    if not intervals:
        return ""
    expression = "+".join(
        f"gte(t,{left / 1000:.3f})*lt(t,{right / 1000:.3f})" for left, right in intervals
    )
    return f"hflip=enable='{expression}',"


def visual_filter(value: Mapping[str, Any]) -> str:
    """Style the composited image before captions; old manifests retain their exact filters."""
    if value.get("schemaVersion") != VISUAL_EFFECTS_SCHEMA_VERSION:
        return ""
    settings = validate_visual_settings(value)
    strength = settings["colorFilterStrength"] / 100
    preset = settings["colorFilter"]
    filters = []
    if strength and preset in {"warm", "cool"}:
        red, blue = (
            (1 + 0.1 * strength, 1 - 0.1 * strength)
            if preset == "warm"
            else (1 - 0.1 * strength, 1 + 0.1 * strength)
        )
        filters.append(f"colorchannelmixer=rr={red:.6f}:bb={blue:.6f}")
    elif strength and preset == "vivid":
        filters.append(
            f"eq=contrast={1 + 0.15 * strength:.6f}:saturation={1 + 0.35 * strength:.6f}"
        )
    elif strength and preset == "monochrome":
        filters.append(f"hue=s={1 - strength:.6f}")
    if settings["overlayOpacity"]:
        color = settings["overlayColor"][1:]
        opacity = settings["overlayOpacity"] / 100
        # Blend at full chroma resolution: on subsampled input drawbox can blend
        # a shared chroma sample repeatedly and make the tint stronger than requested.
        filters.append("format=yuv444p")
        filters.append(f"drawbox=x=0:y=0:w=iw:h=ih:color=0x{color}@{opacity:.2f}:t=fill")
    return ",".join(filters) + "," if filters else ""


def build_audio_filter(pitch: float = 0) -> str:
    validate_effect_settings({"audioPitchSemitones": pitch})
    prefix = (
        f"rubberband=tempo=1:pitch={2 ** (pitch / 12):.12f}:pitchq=consistency:window=long,"
        if pitch
        else ""
    )
    return prefix + "loudnorm=I=-16:TP=-1.5:LRA=11"
