from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from .repository import WorkflowRepository
from .youtube import (
    YOUTUBE_ANALYTICS_REQUIRED_SCOPES,
    YouTubeClient,
    YouTubeCredentialError,
    YouTubeRequestError,
)

ANALYTICS_BATCH_SIZE = 200
ANALYTICS_METRICS = (
    "views",
    "engagedViews",
    "likes",
    "comments",
    "shares",
    "estimatedMinutesWatched",
    "averageViewDuration",
    "averageViewPercentage",
    "subscribersGained",
)
COUNT_METRICS = {
    "views",
    "engagedViews",
    "likes",
    "comments",
    "shares",
    "subscribersGained",
}
AVERAGE_METRICS = {"averageViewDuration", "averageViewPercentage"}
YOUTUBE_REPORTING_TIME_ZONE = ZoneInfo("America/Los_Angeles")


class AnalyticsService:
    """Synchronize owner-authorized YouTube metrics into immutable snapshots."""

    def __init__(self, repository: WorkflowRepository, youtube: YouTubeClient) -> None:
        self._repository = repository
        self._youtube = youtube
        self._sync_lock = asyncio.Lock()

    async def sync(self) -> dict[str, Any]:
        async with self._sync_lock:
            published = await self._repository.list_published_uploads_for_analytics()
            retrieved_at = datetime.now(UTC)
            if not published:
                return {
                    "publishedClips": 0,
                    "synchronizedClips": 0,
                    "retrievedAt": retrieved_at,
                }

            connection = await self._repository.get_youtube_connection()
            scopes = set(connection.get("scopes") or []) if connection else set()
            if not YOUTUBE_ANALYTICS_REQUIRED_SCOPES.issubset(scopes):
                raise YouTubeCredentialError(
                    "Reconnect YouTube to grant read-only analytics access"
                )

            token = await self._youtube.access_token()
            metrics_by_video: dict[str, dict[str, int | float | None]] = {}
            report_end_date = retrieved_at.astimezone(YOUTUBE_REPORTING_TIME_ZONE).date()
            for offset in range(0, len(published), ANALYTICS_BATCH_SIZE):
                batch = published[offset : offset + ANALYTICS_BATCH_SIZE]
                video_ids = [str(item["youtube_video_id"]) for item in batch]
                published_dates = [
                    item["published_at"].astimezone(YOUTUBE_REPORTING_TIME_ZONE).date()
                    for item in batch
                    if isinstance(item.get("published_at"), datetime)
                ]
                start_date = min(published_dates, default=report_end_date)
                if start_date > report_end_date:
                    start_date = report_end_date
                report = await self._youtube.analytics_report(
                    token=token,
                    video_ids=video_ids,
                    start_date=start_date.isoformat(),
                    end_date=report_end_date.isoformat(),
                    metrics=ANALYTICS_METRICS,
                )
                metrics_by_video.update(self._parse_report(report, video_ids))

            snapshots = [
                {
                    **item,
                    "metrics": metrics_by_video[str(item["youtube_video_id"])],
                }
                for item in published
            ]
            synchronized = await self._repository.record_analytics_snapshots(
                snapshots,
                retrieved_at,
            )
            return {
                "publishedClips": len(published),
                "synchronizedClips": synchronized,
                "retrievedAt": retrieved_at,
            }

    @classmethod
    def _parse_report(
        cls,
        payload: Mapping[str, Any],
        requested_video_ids: Sequence[str],
    ) -> dict[str, dict[str, int | float | None]]:
        headers = payload.get("columnHeaders")
        rows = payload.get("rows", [])
        if not isinstance(headers, list) or not isinstance(rows, list):
            raise YouTubeRequestError(
                "YouTube Analytics returned an invalid report",
                retryable=False,
            )
        names = [
            str(header.get("name")) if isinstance(header, Mapping) else ""
            for header in headers
        ]
        if "video" not in names or any(metric not in names for metric in ANALYTICS_METRICS):
            raise YouTubeRequestError(
                "YouTube Analytics omitted required report columns",
                retryable=False,
            )

        defaults: dict[str, int | float | None] = {
            metric: None if metric in AVERAGE_METRICS else 0
            for metric in ANALYTICS_METRICS
        }
        parsed: dict[str, dict[str, int | float | None]] = {
            video_id: dict(defaults) for video_id in requested_video_ids
        }
        video_index = names.index("video")
        requested = set(requested_video_ids)
        for row in rows:
            if not isinstance(row, list) or len(row) != len(names):
                raise YouTubeRequestError(
                    "YouTube Analytics returned a malformed report row",
                    retryable=False,
                )
            video_id = row[video_index]
            if not isinstance(video_id, str) or video_id not in requested:
                continue
            metrics = dict(defaults)
            for metric in ANALYTICS_METRICS:
                metrics[metric] = cls._metric_value(metric, row[names.index(metric)])
            parsed[video_id] = metrics
        return parsed

    @staticmethod
    def _metric_value(metric: str, value: object) -> int | float | None:
        if value is None:
            return None if metric in AVERAGE_METRICS else 0
        if isinstance(value, bool):
            raise YouTubeRequestError(
                f"YouTube Analytics returned an invalid {metric} value",
                retryable=False,
            )
        if not isinstance(value, (int, float, str)):
            raise YouTubeRequestError(
                f"YouTube Analytics returned an invalid {metric} value",
                retryable=False,
            )
        try:
            number = float(value)
        except (TypeError, ValueError) as error:
            raise YouTubeRequestError(
                f"YouTube Analytics returned an invalid {metric} value",
                retryable=False,
            ) from error
        return int(number) if metric in COUNT_METRICS else number
