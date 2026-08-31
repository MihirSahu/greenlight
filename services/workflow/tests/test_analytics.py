from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest

from greenlight_workflow.analytics import ANALYTICS_METRICS, AnalyticsService
from greenlight_workflow.youtube import (
    YOUTUBE_ANALYTICS_REQUIRED_SCOPES,
    YouTubeCredentialError,
)


class AnalyticsRepository:
    def __init__(self, published: list[dict[str, Any]], *, analytics_scope: bool = True) -> None:
        self.published = published
        self.connection = {
            "scopes": list(YOUTUBE_ANALYTICS_REQUIRED_SCOPES) if analytics_scope else []
        }
        self.recorded: tuple[list[dict[str, Any]], datetime] | None = None

    async def list_published_uploads_for_analytics(self) -> list[dict[str, Any]]:
        return list(self.published)

    async def get_youtube_connection(self) -> dict[str, Any]:
        return self.connection

    async def record_analytics_snapshots(
        self,
        snapshots: list[dict[str, Any]],
        retrieved_at: datetime,
    ) -> int:
        self.recorded = (snapshots, retrieved_at)
        return len(snapshots)


class AnalyticsYouTube:
    def __init__(self) -> None:
        self.report_calls: list[dict[str, Any]] = []

    async def access_token(self) -> str:
        return "access-token"

    async def analytics_report(self, **values: Any) -> dict[str, Any]:
        self.report_calls.append(values)
        video_ids = values["video_ids"]
        return {
            "columnHeaders": [
                {"name": "video"},
                *[{"name": metric} for metric in ANALYTICS_METRICS],
            ],
            "rows": [
                [
                    video_ids[0],
                    120,
                    90,
                    14,
                    3,
                    2,
                    80.5,
                    42.25,
                    71.5,
                    4,
                ]
            ],
        }


def published_upload(video_id: str = "video-1") -> dict[str, Any]:
    return {
        "id": uuid4(),
        "workflow_run_id": uuid4(),
        "source_id": uuid4(),
        "youtube_video_id": video_id,
        "published_at": datetime(2026, 8, 30, 12, tzinfo=UTC),
    }


@pytest.mark.asyncio
async def test_sync_records_one_atomic_snapshot_per_published_clip() -> None:
    repository = AnalyticsRepository([published_upload()])
    youtube = AnalyticsYouTube()
    service = AnalyticsService(repository, youtube)  # type: ignore[arg-type]

    result = await service.sync()

    assert result["publishedClips"] == 1
    assert result["synchronizedClips"] == 1
    assert len(youtube.report_calls) == 1
    assert youtube.report_calls[0]["start_date"] == "2026-08-30"
    assert repository.recorded is not None
    snapshots, retrieved_at = repository.recorded
    assert retrieved_at.tzinfo is UTC
    assert snapshots[0]["metrics"] == {
        "views": 120,
        "engagedViews": 90,
        "likes": 14,
        "comments": 3,
        "shares": 2,
        "estimatedMinutesWatched": 80.5,
        "averageViewDuration": 42.25,
        "averageViewPercentage": 71.5,
        "subscribersGained": 4,
    }


@pytest.mark.asyncio
async def test_sync_requires_the_analytics_oauth_scope() -> None:
    repository = AnalyticsRepository([published_upload()], analytics_scope=False)
    service = AnalyticsService(repository, AnalyticsYouTube())  # type: ignore[arg-type]

    with pytest.raises(YouTubeCredentialError, match="Reconnect YouTube"):
        await service.sync()

    assert repository.recorded is None


@pytest.mark.asyncio
async def test_sync_uses_youtube_pacific_date_for_publication_boundary() -> None:
    upload = published_upload()
    upload["published_at"] = datetime(2026, 8, 30, 6, 30, tzinfo=UTC)
    repository = AnalyticsRepository([upload])
    youtube = AnalyticsYouTube()
    service = AnalyticsService(repository, youtube)  # type: ignore[arg-type]

    await service.sync()

    assert youtube.report_calls[0]["start_date"] == "2026-08-29"


@pytest.mark.asyncio
async def test_sync_without_publications_is_a_noop_without_credentials() -> None:
    repository = AnalyticsRepository([], analytics_scope=False)
    youtube = AnalyticsYouTube()
    service = AnalyticsService(repository, youtube)  # type: ignore[arg-type]

    result = await service.sync()

    assert result["publishedClips"] == 0
    assert result["synchronizedClips"] == 0
    assert youtube.report_calls == []
