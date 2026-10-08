from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from time import monotonic
from typing import Any, Literal
from uuid import UUID

import httpx
from pydantic import BaseModel, Field

from .repository import InvalidWorkflowTransitionError, WorkflowRepository, WorkflowRunRecord
from .youtube import (
    YouTubeClient,
    YouTubeConfigurationError,
    YouTubeCredentialError,
    YouTubeRequestError,
)

# ISO 3166-1 country/territory codes. A long block list alone is not worldwide:
# require every code, or YouTube's explicit empty allow list.
WORLD_REGIONS = frozenset(
    """
AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO
BQ BR BS BT BV BW BY BZ CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ
DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR GA GB GD GE GF GG GH GI GL GM GN GP
GQ GR GS GT GU GW GY HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP KE KG
KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML
MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE
PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS RU RW SA SB SC SD SE SG SH SI SJ SK SL
SM SN SO SR SS ST SV SX SY SZ TC TD TF TG TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG UM
US UY UZ VA VC VE VG VI VN VU WF WS YE YT ZA ZM ZW
""".split()
)

AvailabilityStatus = Literal[
    "checking",
    "no_restriction_reported",
    "restricted",
    "blocked_worldwide",
    "unavailable",
    "private",
    "processing",
    "unknown",
]


class ViewingAvailability(BaseModel):
    status: AvailabilityStatus
    reason: str
    checkedAt: datetime
    lastSuccessfulCheckAt: datetime | None = None
    allowedCountries: list[str] | None = None
    blockedCountries: list[str] | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    failureCount: int = Field(default=0, ge=0)
    claimStatus: Literal["unknown"] = "unknown"
    strikeStatus: Literal["unknown"] = "unknown"


def classify_video(video: Mapping[str, Any] | None, now: datetime) -> ViewingAvailability:
    result = ViewingAvailability(
        status="unknown",
        reason="YouTube did not provide enough availability information",
        checkedAt=now,
        lastSuccessfulCheckAt=now,
    )
    if video is None:
        result.status = "unavailable"
        result.reason = "Video was not returned by YouTube; check Studio for the reason"
        return result
    status = video.get("status")
    details = video.get("contentDetails")
    processing = video.get("processingDetails")
    if not isinstance(status, Mapping):
        return result
    result.evidence = {
        key: status[key]
        for key in (
            "uploadStatus",
            "privacyStatus",
            "rejectionReason",
            "failureReason",
            "embeddable",
        )
        if key in status
    }
    if isinstance(processing, Mapping):
        result.evidence["processingStatus"] = processing.get("processingStatus")
    if status.get("uploadStatus") in {"failed", "rejected", "deleted"}:
        result.status = "unavailable"
        reason = status.get("rejectionReason") or status.get("failureReason")
        result.reason = f"YouTube reports {status['uploadStatus']}" + (
            f": {reason}" if reason else ""
        )
        return result
    if isinstance(processing, Mapping) and processing.get("processingStatus") in {
        "failed",
        "terminated",
    }:
        result.status, result.reason = (
            "unavailable",
            "YouTube reports processing failed or terminated",
        )
        return result
    restriction = details.get("regionRestriction") if isinstance(details, Mapping) else None
    if restriction is not None:
        if not isinstance(restriction, Mapping):
            return result
        for key, attribute in (("allowed", "allowedCountries"), ("blocked", "blockedCountries")):
            if key in restriction:
                countries = restriction[key]
                if not isinstance(countries, list) or any(
                    not isinstance(code, str)
                    or len(code) != 2
                    or not code.isupper()
                    or not code.isascii()
                    or not code.isalpha()
                    for code in countries
                ):
                    return result
                setattr(result, attribute, sorted(set(countries)))
        if result.allowedCountries is not None and result.blockedCountries is not None:
            return result  # Contradictory response; do not guess.
        result.evidence["regionRestriction"] = dict(restriction)
        if result.allowedCountries == [] or (
            result.blockedCountries is not None and WORLD_REGIONS.issubset(result.blockedCountries)
        ):
            result.status = "blocked_worldwide"
            result.reason = "YouTube reports viewing blocked worldwide"
            return result
        if result.allowedCountries is not None or result.blockedCountries:
            result.status = "restricted"
            result.reason = "YouTube reports country restrictions"
            return result
        if "blocked" not in restriction:
            return result
    if status.get("privacyStatus") == "private":
        result.status, result.reason = "private", "Video is private"
    elif status.get("uploadStatus") == "uploaded" or (
        isinstance(processing, Mapping) and processing.get("processingStatus") == "processing"
    ):
        result.status, result.reason = "processing", "YouTube is still processing the video"
    elif (
        status.get("uploadStatus") == "processed"
        and status.get("privacyStatus")
        in {
            "public",
            "unlisted",
        }
        and isinstance(details, Mapping)
    ):
        result.status = "no_restriction_reported"
        result.reason = "No viewing restriction reported by the API; playback is not guaranteed"
    return result


class AvailabilityService:
    def __init__(self, repository: WorkflowRepository, youtube: YouTubeClient) -> None:
        self._repository = repository
        self._youtube = youtube
        self._retry_at = 0.0

    async def check_due(self, upload_id: UUID | None = None) -> list[ViewingAvailability]:
        if upload_id is None and (not self._youtube.configured or monotonic() < self._retry_at):
            return []
        uploads = await self._repository.claim_availability_checks(upload_id)
        if not uploads:
            return []
        now = datetime.now(UTC)
        try:
            token = await self._youtube.access_token()
            videos = await self._youtube.get_videos(
                token,
                [str(upload["youtube_video_id"]) for upload in uploads],
            )
        except (
            YouTubeConfigurationError,
            YouTubeCredentialError,
            YouTubeRequestError,
            httpx.HTTPError,
        ) as error:
            # Persist an observation error, never alter upload/graph state or claim/strike status.
            results = []
            for upload in uploads:
                previous = upload.get("viewing_availability") or {}
                failures = min(int(previous.get("failureCount", 0)) + 1, 10)
                message = (
                    "Reconnect the YouTube channel to check availability"
                    if isinstance(error, (YouTubeConfigurationError, YouTubeCredentialError))
                    else "YouTube availability check failed; it will be retried"
                )
                result = ViewingAvailability(
                    status="unknown",
                    reason="Availability could not be checked",
                    checkedAt=now,
                    lastSuccessfulCheckAt=previous.get("lastSuccessfulCheckAt"),
                    error=message,
                    failureCount=failures,
                )
                delay = max(
                    min(60 * 2 ** (failures - 1), 21_600),
                    error.retry_after_seconds or 0 if isinstance(error, YouTubeRequestError) else 0,
                )
                self._retry_at = max(self._retry_at, monotonic() + delay)
                await self._save(upload, result, delay, upload_id)
                results.append(result)
            return results
        by_id = {video["id"]: video for video in videos}
        results = []
        for upload in uploads:
            result = classify_video(by_id.get(upload["youtube_video_id"]), now)
            await self._save(upload, result, self._delay(upload, now), upload_id)
            results.append(result)
        return results

    async def _save(
        self,
        upload: WorkflowRunRecord,
        result: ViewingAvailability,
        delay: int,
        requested_id: UUID | None,
    ) -> None:
        saved = await self._repository.save_viewing_availability(
            upload,
            result.model_dump(mode="json"),
            delay,
        )
        if not saved and requested_id is not None:
            raise InvalidWorkflowTransitionError(
                "Publication changed while availability was checked"
            )

    @staticmethod
    def _delay(upload: WorkflowRunRecord, now: datetime) -> int:
        age = (now - (upload.get("published_at") or upload["created_at"])).total_seconds()
        return 120 if age < 3_600 else 3_600 if age < 86_400 else 86_400
