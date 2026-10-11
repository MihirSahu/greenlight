"""Versioned title/header and Cherbi branding shared by preview and final renders."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .ingestion import SourceValidationError
from .scene_metadata import BannerTitle

BRANDING_SCHEMA_VERSION = 1
WATERMARK_LAYOUT_VERSION = 2
HEADER_HEIGHT = 240  # Coordinates use the same 1080 x 1920 canvas as subtitles.
CHERRY_ICON = Path(__file__).parent / "assets" / "cherbi-cherries.png"


def branding_settings(value: Mapping[str, Any]) -> dict[str, bool]:
    result = {}
    for key in ("titleBannerEnabled", "cherbiWatermarkEnabled"):
        enabled = value.get(key, False)
        if not isinstance(enabled, bool):
            raise SourceValidationError("Video branding toggles must be booleans")
        result[key] = enabled
    return result


def validate_branding(value: Mapping[str, Any]) -> dict[str, Any]:
    try:
        if value["schemaVersion"] != BRANDING_SCHEMA_VERSION:
            raise ValueError("Unsupported branding version")
        layout_version = value.get("watermarkLayoutVersion", 1)
        if type(layout_version) is not int or layout_version not in {1, WATERMARK_LAYOUT_VERSION}:
            raise ValueError("Unsupported watermark layout")
        flags = branding_settings(value)
        if not set(flags).issubset(value):
            raise ValueError("Missing branding toggles")
        if flags["titleBannerEnabled"]:
            BannerTitle(title=value["bannerTitle"])
        elif value.get("bannerTitle") is not None:
            raise ValueError("Unexpected banner text")
        if flags["cherbiWatermarkEnabled"]:
            if not re.fullmatch(r"[0-9a-f]{64}", value["iconChecksum"]):
                raise ValueError("Invalid watermark checksum")
        elif value.get("iconChecksum") is not None:
            raise ValueError("Unexpected watermark icon")
        return dict(value)
    except (KeyError, TypeError, ValueError) as error:
        raise SourceValidationError("The reviewed branding manifest is invalid") from error


def banner_font_size(title: str) -> int:
    # Conservative upper bound for bold Latin glyphs, including unusually wide
    # all-caps titles. Leave 60px horizontal margins and room for the outline.
    units = sum(
        0.4 if char.isspace() else 1.2 if char in "WMwm" else 0.9 if char.isupper() else 0.7
        for char in title
    )
    return min(72, int(950 / max(1, units)))


def branding_ass(branding: Mapping[str, Any], duration_ms: int) -> str:
    validate_branding(branding)
    end = duration_ms // 10
    hours, end = divmod(end, 360_000)
    minutes, end = divmod(end, 6_000)
    seconds, fraction = divmod(end, 100)
    end_time = f"{hours}:{minutes:02d}:{seconds:02d}.{fraction:02d}"
    header = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\n"
        "WrapStyle: 2\nScaledBorderAndShadow: yes\n\n[V4+ Styles]\n"
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,"
        "BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,"
        "BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding\n"
        "Style: Banner,DejaVu Sans,72,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,"
        "-1,0,0,0,100,100,0,0,1,1,0,5,60,60,0,1\n"
        "Style: Cherbi,DejaVu Sans,64,&H00FFFFFF,&H00FFFFFF,&H00101010,&H80000000,"
        "-1,-1,0,0,100,100,0,0,1,5,2,3,0,0,0,1\n\n[Events]\n"
        "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n"
    )
    events = []
    if branding["titleBannerEnabled"]:
        title = str(branding["bannerTitle"])
        events.append(
            f"Dialogue: 0,0:00:00.00,{end_time},Banner,,0,0,0,,"
            rf"{{\an5\pos(540,120)\fs{banner_font_size(title)}}}{title}"
        )
    if branding["cherbiWatermarkEnabled"]:
        x, y = (948, 1880) if branding.get("watermarkLayoutVersion", 1) == 2 else (928, 1780)
        events.append(
            f"Dialogue: 1,0:00:00.00,{end_time},Cherbi,,0,0,0,,"
            rf"{{\an3\pos({x},{y})}}Cherbi"
        )
    return header + "\n".join(events) + "\n"


def filter_path(path: Path) -> str:
    # Escape both filter-option and filtergraph parsing. Paths are supplied by
    # the artifact store, never by banner text or other model output.
    return str(path.resolve()).replace("\\", "\\\\").replace(":", "\\:").replace("'", "'\\''")


def branding_filter(
    base: str,
    branding: Mapping[str, Any],
    ass_path: Path,
    icon_path: Path | None,
    *,
    width: int,
    height: int,
) -> str:
    """Base already contains captions, flips, filters and the original footage."""
    header_height = round(height * HEADER_HEIGHT / 1920 / 2) * 2
    if branding["titleBannerEnabled"]:
        base += f",pad={width}:{height}:0:{header_height}:color=black"
        base += (
            f",drawbox=x={round(width * 0.04)}:y={header_height - max(2, round(height / 320))}:"
            f"w={round(width * 0.92)}:h={max(2, round(height / 320))}:color=0xFF334D:t=fill"
        )
    base += f",ass=filename='{filter_path(ass_path)}'"
    if branding["cherbiWatermarkEnabled"]:
        if icon_path is None:
            raise SourceValidationError("The reviewed Cherbi icon is missing")
        size = max(2, round(width * 96 / 1080 / 2) * 2)
        x, y = (960, 1790) if branding.get("watermarkLayoutVersion", 1) == 2 else (940, 1690)
        base += (
            f"[cherbi_base];movie=filename='{filter_path(icon_path)}':dec_threads=1,"
            f"loop=loop=-1:size=1:start=0,setpts=N/(25*TB),scale={size}:{size}[cherbi_icon];"
            f"[cherbi_base][cherbi_icon]overlay=x={round(width * x / 1080)}:"
            f"y={round(height * y / 1920)}:shortest=1:format=auto"
        )
    return base
