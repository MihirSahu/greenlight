"""Scene-cut detection shared by boundary selection and rendering."""

from __future__ import annotations

import re
from pathlib import Path

from .media_process import run_media_command


async def detect_scenes(
    ffmpeg_path: str,
    source_path: Path,
    start_ms: int,
    end_ms: int,
    threshold: float,
    video_stream_index: int,
    video_timeline_offset_ms: int,
    *,
    analysis_width: int | None = None,
) -> list[int]:
    scale = f"scale=w='min(iw,{analysis_width})':h=-2," if analysis_width else ""
    result = await run_media_command(
        [
            ffmpeg_path,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "info",
            "-ss",
            f"{start_ms / 1000:.3f}",
            "-t",
            f"{(end_ms - start_ms) / 1000:.3f}",
            "-i",
            str(source_path),
            "-map",
            f"0:{video_stream_index}",
            "-vf",
            f"setpts=PTS-STARTPTS,{scale}select='gt(scene,{threshold})',showinfo",
            "-an",
            "-f",
            "null",
            "-",
        ],
        timeout_seconds=max(120, (end_ms - start_ms) / 1000 * 4),
    )
    text = result.stderr.decode("utf-8", errors="replace")
    video_start_delay_ms = max(0, video_timeline_offset_ms - start_ms)
    values = [
        round(float(value) * 1000) + video_start_delay_ms
        for value in re.findall(r"pts_time:([0-9.]+)", text)
    ]
    return sorted({value for value in values if 0 < value < end_ms - start_ms})
