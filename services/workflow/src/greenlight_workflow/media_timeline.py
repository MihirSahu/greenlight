from __future__ import annotations

from collections.abc import Mapping


class MediaTimelineError(ValueError):
    pass


def stream_timeline_range_ms(
    technical_metadata: object,
    stream_index: int,
) -> tuple[int, int]:
    """Return a selected stream's half-open range on the normalized source timeline."""

    if not isinstance(technical_metadata, Mapping):
        raise MediaTimelineError("The probed media timeline is missing")
    streams_value = technical_metadata.get("streams")
    if not isinstance(streams_value, list):
        raise MediaTimelineError("The probed media streams are missing")
    stream = next(
        (
            item
            for item in streams_value
            if isinstance(item, Mapping) and item.get("index") == stream_index
        ),
        None,
    )
    if stream is None:
        raise MediaTimelineError("The selected media stream is unavailable")
    try:
        timeline_origin_ms = int(technical_metadata.get("timelineOriginMs", 0))
        start_value = stream.get("startTimeMs")
        stream_start_ms = timeline_origin_ms if start_value is None else int(start_value)
        start_ms = stream_start_ms - timeline_origin_ms
        duration_value = stream.get("durationMs")
        if duration_value is None:
            end_ms = int(technical_metadata["durationMs"])
        else:
            end_ms = start_ms + int(duration_value)
    except (KeyError, TypeError, ValueError) as error:
        raise MediaTimelineError("The selected media stream timeline is invalid") from error
    if start_ms < 0 or end_ms <= start_ms:
        raise MediaTimelineError("The selected media stream timeline is invalid")
    return start_ms, end_ms


def primary_video_timeline_range_ms(technical_metadata: object) -> tuple[int, int]:
    if not isinstance(technical_metadata, Mapping):
        raise MediaTimelineError("The primary video metadata is missing")
    try:
        stream_index = int(technical_metadata["primaryVideoStreamIndex"])
    except (KeyError, TypeError, ValueError) as error:
        raise MediaTimelineError("The primary video stream index is invalid") from error
    return stream_timeline_range_ms(technical_metadata, stream_index)
