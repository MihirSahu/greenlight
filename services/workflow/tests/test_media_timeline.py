import pytest

from greenlight_workflow.media_timeline import (
    MediaTimelineError,
    primary_video_timeline_range_ms,
    stream_timeline_range_ms,
)


def technical_metadata() -> dict[str, object]:
    return {
        "durationMs": 20_000,
        "timelineOriginMs": 1_000,
        "primaryVideoStreamIndex": 2,
        "streams": [
            {
                "index": 1,
                "type": "audio",
                "startTimeMs": 1_000,
                "durationMs": 20_000,
            },
            {
                "index": 2,
                "type": "video",
                "startTimeMs": 3_500,
                "durationMs": 15_000,
            },
        ],
    }


def test_stream_range_is_normalized_to_the_source_timeline() -> None:
    assert stream_timeline_range_ms(technical_metadata(), 2) == (2_500, 17_500)
    assert primary_video_timeline_range_ms(technical_metadata()) == (2_500, 17_500)


def test_stream_range_rejects_missing_streams() -> None:
    with pytest.raises(MediaTimelineError, match="unavailable"):
        stream_timeline_range_ms(technical_metadata(), 99)
