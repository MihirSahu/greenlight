from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from test_youtube import OAuthRepository, youtube_settings

from greenlight_workflow.availability import WORLD_REGIONS, AvailabilityService, classify_video
from greenlight_workflow.repository import InvalidWorkflowTransitionError
from greenlight_workflow.youtube import YouTubeClient, YouTubeRequestError

NOW = datetime(2026, 10, 8, tzinfo=UTC)


def video(**changes):
    return {
        "id": "video-1",
        "status": {"uploadStatus": "processed", "privacyStatus": "public"},
        "contentDetails": {},
        **changes,
    }


@pytest.mark.parametrize(
    "restriction,expected",
    [
        ({"allowed": []}, "blocked_worldwide"),
        ({"blocked": sorted(WORLD_REGIONS)}, "blocked_worldwide"),
        ({"blocked": sorted(WORLD_REGIONS - {"US"})}, "restricted"),
        ({"blocked": ["US"]}, "restricted"),
        ({"allowed": ["US", "CA"]}, "restricted"),
        ({"blocked": []}, "no_restriction_reported"),
        ({}, "unknown"),
        ({"blocked": "US"}, "unknown"),
        ({"allowed": [], "blocked": []}, "unknown"),
        ({"blocked": [123]}, "unknown"),
        ({"blocked": ["ÖÄ"]}, "unknown"),
    ],
)
def test_country_restrictions(restriction, expected):
    result = classify_video(video(contentDetails={"regionRestriction": restriction}), NOW)
    assert result.status == expected
    assert result.claimStatus == result.strikeStatus == "unknown"


def test_aniplex_regression_public_processed_can_be_blocked_worldwide():
    assert len(WORLD_REGIONS) == 249
    result = classify_video(
        video(
            status={"privacyStatus": "public", "uploadStatus": "processed", "embeddable": False},
            contentDetails={"regionRestriction": {"blocked": sorted(WORLD_REGIONS)}},
        ),
        NOW,
    )
    assert result.status == "blocked_worldwide"
    assert result.evidence["privacyStatus"] == "public"
    assert result.strikeStatus == "unknown"


@pytest.mark.parametrize(
    "item,expected",
    [
        (video(processingDetails={"processingStatus": "failed"}), "unavailable"),
        (video(processingDetails={"processingStatus": "terminated"}), "unavailable"),
        (None, "unavailable"),
        ({}, "unknown"),
        (video(contentDetails=None), "unknown"),
        (video(status={"privacyStatus": "private", "uploadStatus": "processed"}), "private"),
        (video(status={"privacyStatus": "public", "uploadStatus": "uploaded"}), "processing"),
        (
            video(
                status={
                    "privacyStatus": "public",
                    "uploadStatus": "rejected",
                    "rejectionReason": "copyright",
                }
            ),
            "unavailable",
        ),
        (video(status={"privacyStatus": "public", "uploadStatus": "deleted"}), "unavailable"),
        (video(status={"privacyStatus": "public", "uploadStatus": "failed"}), "unavailable"),
        (video(), "no_restriction_reported"),
        (
            video(
                status={"privacyStatus": "public", "uploadStatus": "processed", "embeddable": False}
            ),
            "no_restriction_reported",
        ),
    ],
)
def test_upload_privacy_and_missing_video_are_not_claim_or_strike_checks(item, expected):
    result = classify_video(item, NOW)
    assert result.status == expected
    assert result.claimStatus == result.strikeStatus == "unknown"


def service_fixture():
    upload = {
        "id": uuid4(),
        "youtube_video_id": "video-1",
        "created_at": datetime.now(UTC),
        "published_at": datetime.now(UTC),
        "availability_check_token": uuid4(),
        "viewing_availability": {},
    }
    repo = SimpleNamespace(
        claim_availability_checks=AsyncMock(return_value=[upload]),
        save_viewing_availability=AsyncMock(return_value=True),
    )
    youtube = SimpleNamespace(
        configured=True,
        access_token=AsyncMock(return_value="token"),
        get_videos=AsyncMock(return_value=[video()]),
    )
    return AvailabilityService(repo, youtube), repo, youtube, upload


@pytest.mark.asyncio
async def test_background_checks_completed_upload_without_touching_run_or_upload_state():
    service, repo, youtube, upload = service_fixture()
    results = await service.check_due()
    youtube.get_videos.assert_awaited_once_with("token", ["video-1"])
    assert results[0].status == "no_restriction_reported"
    saved_upload, observation, delay = repo.save_viewing_availability.call_args.args
    assert saved_upload == upload
    assert delay == 120
    assert observation["failureCount"] == 0
    # The repository only receives a viewing observation, never a publication status transition.
    assert "privacyStatus" not in observation
    assert observation["evidence"]["privacyStatus"] == "public"


@pytest.mark.asyncio
async def test_missing_video_is_unavailable_and_does_not_abort_batch():
    service, repo, youtube, upload = service_fixture()
    repo.claim_availability_checks.return_value = [
        upload,
        {**upload, "id": uuid4(), "youtube_video_id": "missing"},
    ]
    results = await service.check_due()
    assert [item.status for item in results] == ["no_restriction_reported", "unavailable"]
    assert repo.save_viewing_availability.await_count == 2


@pytest.mark.asyncio
async def test_quota_backoff_is_persisted_and_stops_background_batch_storm():
    service, repo, youtube, upload = service_fixture()
    upload["viewing_availability"] = {"failureCount": 2, "lastSuccessfulCheckAt": NOW.isoformat()}
    youtube.get_videos.side_effect = YouTubeRequestError(
        "quota", retryable=True, retry_after_seconds=600
    )
    result = (await service.check_due())[0]
    assert result.status == "unknown"
    assert result.failureCount == 3
    assert result.lastSuccessfulCheckAt == NOW
    assert repo.save_viewing_availability.call_args.args[2] == 600
    assert await service.check_due() == []
    assert repo.claim_availability_checks.await_count == 1
    # An explicit refresh can bypass the process backoff; DB leases/rate limits still apply.
    await service.check_due(upload["id"])
    assert repo.claim_availability_checks.await_count == 2


@pytest.mark.asyncio
async def test_stale_manual_observation_is_not_reported_as_saved():
    service, repo, _, upload = service_fixture()
    repo.save_viewing_availability.return_value = False
    with pytest.raises(InvalidWorkflowTransitionError):
        await service.check_due(upload["id"])


@pytest.mark.parametrize("age,delay", [(0, 120), (3601, 3600), (86401, 86400)])
def test_checks_slow_down_after_publication(age, delay):
    assert AvailabilityService._delay({"published_at": NOW - timedelta(seconds=age)}, NOW) == delay


@pytest.mark.asyncio
async def test_batched_youtube_request_has_content_details_and_validates_response(tmp_path):
    def handler(request):
        assert request.url.params["part"] == "status,processingDetails,contentDetails"
        assert request.url.params["id"] == "video-1,video-2"
        return httpx.Response(200, json={"items": [video()]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        youtube = YouTubeClient(youtube_settings(tmp_path), OAuthRepository(), client=client)
        assert await youtube.get_videos("token", ["video-1", "video-2"]) == [video()]
        with pytest.raises(ValueError):
            await youtube.get_videos("token", [str(i) for i in range(51)])


@pytest.mark.asyncio
async def test_malformed_list_is_a_check_error_not_an_empty_video_list(tmp_path):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={}))
    ) as client:
        youtube = YouTubeClient(youtube_settings(tmp_path), OAuthRepository(), client=client)
        with pytest.raises(YouTubeRequestError):
            await youtube.get_videos("token", ["video-1"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ready,enabled,paused,expected",
    [
        (True, True, False, 1),
        (True, True, True, 0),
        (True, False, False, 0),
        (False, True, False, 0),
    ],
)
async def test_observation_loop_respects_pause_and_execution_without_graph_work(
    tmp_path, ready, enabled, paused, expected
):
    from greenlight_workflow.runtime import WorkflowRuntime

    runtime = WorkflowRuntime(
        youtube_settings(tmp_path).model_copy(update={"workflow_executor_enabled": enabled})
    )
    runtime.database_ready = ready
    runtime.repository.is_global_paused = AsyncMock(return_value=paused)
    runtime.availability.check_due = AsyncMock()

    class OneIteration:
        done = False

        def is_set(self):
            return self.done

        async def wait(self):
            self.done = True

    runtime._stop_event = OneIteration()
    try:
        await runtime._availability_loop()
        assert runtime.availability.check_due.await_count == expected
    finally:
        await runtime.analysis.aclose()
        await runtime.publishing.aclose()
