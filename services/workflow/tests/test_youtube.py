from __future__ import annotations

import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet

from greenlight_workflow.config import Settings
from greenlight_workflow.publishing import PublicationMetadata, PublishingService
from greenlight_workflow.workflow_errors import (
    WorkflowDeferredError,
    WorkflowUserActionRequiredError,
)
from greenlight_workflow.youtube import (
    YOUTUBE_SCOPES,
    CredentialCipher,
    YouTubeClient,
    YouTubeCredentialError,
    YouTubeRequestError,
)


class OAuthRepository:
    def __init__(self) -> None:
        self.state_hash: str | None = None
        self.connection: dict[str, Any] | None = None

    async def begin_youtube_oauth(self, state_hash: str, _expires_at: object) -> None:
        self.state_hash = state_hash

    async def consume_youtube_oauth_state(self, state_hash: str) -> None:
        assert state_hash == self.state_hash
        self.state_hash = None

    async def save_youtube_connection(self, **values: Any) -> None:
        self.connection = {
            **values,
            "connected_at": None,
        }

    async def get_youtube_connection(self) -> Mapping[str, Any] | None:
        return self.connection


def youtube_settings(tmp_path: Path) -> Settings:
    return Settings(
        source_root=tmp_path / "sources",
        work_root=tmp_path / "work",
        output_root=tmp_path / "output",
        youtube_client_id="client-id",
        youtube_client_secret="client-secret",
        youtube_credential_encryption_key=Fernet.generate_key().decode(),
    )


@pytest.mark.asyncio
async def test_oauth_uses_state_offline_access_and_encrypted_refresh_token(
    tmp_path: Path,
) -> None:
    repository = OAuthRepository()
    token_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_calls
        if request.url.path == "/token":
            token_calls += 1
            return httpx.Response(
                200,
                json={
                    "access_token": "access-token",
                    "refresh_token": "refresh-token",
                    "scope": " ".join(YOUTUBE_SCOPES),
                },
            )
        assert request.url.path.endswith("/channels")
        assert request.url.params["mine"] == "true"
        return httpx.Response(
            200,
            json={"items": [{"id": "channel-1", "snippet": {"title": "Test channel"}}]},
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    settings = youtube_settings(tmp_path)
    youtube = YouTubeClient(
        settings,
        repository,  # type: ignore[arg-type]
        client=client,
    )
    authorization_url = await youtube.begin_oauth()
    query = parse_qs(urlsplit(authorization_url).query)
    assert query["access_type"] == ["offline"]
    assert query["prompt"] == ["consent"]
    assert set(query["scope"][0].split()) == set(YOUTUBE_SCOPES)
    assert query["state"]

    status = await youtube.complete_oauth("authorization-code", query["state"][0])

    assert status["connected"] is True
    assert status["channelTitle"] == "Test channel"
    assert status["analyticsReady"] is True
    assert repository.connection is not None
    ciphertext = repository.connection["refresh_token_ciphertext"]
    assert "refresh-token" not in ciphertext
    assert (
        CredentialCipher(settings.youtube_credential_encryption_key.get_secret_value()).decrypt(
            ciphertext
        )
        == "refresh-token"
    )
    assert await youtube.access_token() == "access-token"
    assert token_calls == 1
    await client.aclose()


@pytest.mark.asyncio
async def test_analytics_report_uses_filtered_top_video_query(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v2/reports"
        assert request.url.params["ids"] == "channel==MINE"
        assert request.url.params["dimensions"] == "video"
        assert request.url.params["filters"] == "video==video-1,video-2"
        assert request.url.params["sort"] == "-views"
        assert request.url.params["maxResults"] == "2"
        return httpx.Response(200, json={"columnHeaders": [], "rows": []})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    youtube = YouTubeClient(
        youtube_settings(tmp_path),
        OAuthRepository(),  # type: ignore[arg-type]
        client=client,
    )

    report = await youtube.analytics_report(
        token="access-token",
        video_ids=["video-1", "video-2"],
        start_date="2026-08-01",
        end_date="2026-08-31",
        metrics=["views"],
    )

    assert report == {"columnHeaders": [], "rows": []}
    await client.aclose()


class PublicationRepository:
    def __init__(self, upload: dict[str, Any]) -> None:
        self.upload = upload
        self.events: list[str] = []
        self.oldest_id: object = upload["id"]

    async def get_publication_queue(self, *_args: object) -> list[Mapping[str, Any]]:
        return [dict(self.upload)]

    async def get_oldest_pending_upload_id(self) -> object:
        return self.oldest_id

    async def update_youtube_upload(self, **values: Any) -> None:
        self.upload.update(
            {
                "status": values["status"],
                "response_metadata": dict(values["response_metadata"]),
                "resumable_session_uri_ciphertext": values["session_uri_ciphertext"],
                "error": values["error"],
            }
        )
        if values["youtube_video_id"]:
            self.upload["youtube_video_id"] = values["youtube_video_id"]
        self.events.append(values["event_type"])


class PublicationYouTube:
    def __init__(self) -> None:
        self.public_calls = 0

    async def aclose(self) -> None:
        return None

    async def access_token(self) -> str:
        return "access"

    async def create_upload_session(self, **_values: object) -> str:
        return "https://upload.example/session"

    async def upload_chunk(self, **_values: object) -> httpx.Response:
        return httpx.Response(201, json={"id": "video-1"})

    async def query_upload(self, *_args: object) -> httpx.Response:
        return httpx.Response(308)

    async def get_video(self, *_args: object) -> Mapping[str, Any]:
        return {
            "status": {"privacyStatus": "private", "uploadStatus": "processed"},
            "processingDetails": {"processingStatus": "succeeded"},
        }

    async def make_public(self, *_args: object) -> Mapping[str, Any]:
        self.public_calls += 1
        return {"id": "video-1", "status": {"privacyStatus": "public"}}

    @staticmethod
    def response_video_id(response: httpx.Response) -> str | None:
        return response.json().get("id")

    @staticmethod
    def acknowledged_bytes(_response: httpx.Response) -> int:
        return 0


def publication_record(path: str, checksum: str) -> dict[str, Any]:
    return {
        "id": uuid4(),
        "workflow_run_id": uuid4(),
        "clip_candidate_id": uuid4(),
        "status": "ready",
        "publication_metadata": {
            "title": "Clip title",
            "description": "Description",
            "tags": ["topic"],
            "categoryId": "22",
            "madeForKids": False,
            "containsSyntheticMedia": False,
        },
        "artifact_path": path,
        "artifact_checksum": checksum,
        "response_metadata": {},
        "resumable_session_uri_ciphertext": None,
        "youtube_video_id": None,
        "error": None,
    }


def test_publication_metadata_enforces_youtube_byte_and_tag_limits() -> None:
    values = {
        "title": "Clip title",
        "description": "Description",
        "tags": ["topic"],
        "categoryId": "22",
        "madeForKids": False,
        "containsSyntheticMedia": False,
    }
    with pytest.raises(ValueError, match="5,000 UTF-8 bytes"):
        PublicationMetadata.model_validate({**values, "description": "é" * 3_000})
    with pytest.raises(ValueError, match="500 characters"):
        PublicationMetadata.model_validate({**values, "tags": ["tag with many spaces" * 5] * 6})


@pytest.mark.asyncio
async def test_publication_honors_youtube_retry_after(tmp_path: Path) -> None:
    settings = youtube_settings(tmp_path)
    artifact = settings.work_root / "clips" / "final.mp4"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"final-video")
    record = publication_record(
        artifact.relative_to(settings.work_root).as_posix(),
        hashlib.sha256(artifact.read_bytes()).hexdigest(),
    )
    repository = PublicationRepository(record)

    class RateLimitedYouTube(PublicationYouTube):
        async def create_upload_session(self, **_values: object) -> str:
            raise YouTubeRequestError(
                "quota cooling down",
                retryable=True,
                status_code=429,
                retry_after_seconds=120,
            )

    service = PublishingService(
        settings,
        repository,  # type: ignore[arg-type]
        youtube=RateLimitedYouTube(),  # type: ignore[arg-type]
    )

    with pytest.raises(WorkflowDeferredError) as raised:
        await service.publish_next(
            {
                "workflow_run_id": str(record["workflow_run_id"]),
                "source_id": str(uuid4()),
            },
            7,
        )

    assert raised.value.retry_after_seconds == 120
    assert repository.upload["status"] == "retryable"


@pytest.mark.asyncio
async def test_private_upload_defers_without_holding_the_executor(
    tmp_path: Path,
) -> None:
    settings = youtube_settings(tmp_path)
    artifact = settings.work_root / "clips" / "final.mp4"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"final-video")
    record = publication_record(
        artifact.relative_to(settings.work_root).as_posix(),
        hashlib.sha256(artifact.read_bytes()).hexdigest(),
    )
    repository = PublicationRepository(record)
    youtube = PublicationYouTube()
    service = PublishingService(
        settings,
        repository,  # type: ignore[arg-type]
        youtube=youtube,  # type: ignore[arg-type]
    )

    with pytest.raises(WorkflowDeferredError, match="processing the private upload"):
        await service.publish_next(
            {
                "workflow_run_id": str(record["workflow_run_id"]),
                "source_id": str(uuid4()),
            },
            7,
        )

    assert repository.upload["status"] == "private_processing"
    assert repository.upload["youtube_video_id"] == "video-1"
    assert repository.events == [
        "youtube_upload_started",
        "youtube_upload_chunk_started",
        "youtube_private_upload_completed",
    ]


@pytest.mark.asyncio
async def test_processing_reconciliation_then_immediate_publication(tmp_path: Path) -> None:
    settings = youtube_settings(tmp_path)
    artifact = settings.work_root / "clips" / "final.mp4"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"final-video")
    record = publication_record(
        artifact.relative_to(settings.work_root).as_posix(),
        hashlib.sha256(artifact.read_bytes()).hexdigest(),
    )
    record.update({"status": "private_processing", "youtube_video_id": "video-1"})
    repository = PublicationRepository(record)
    youtube = PublicationYouTube()
    service = PublishingService(
        settings,
        repository,  # type: ignore[arg-type]
        youtube=youtube,  # type: ignore[arg-type]
    )
    state = {
        "workflow_run_id": str(record["workflow_run_id"]),
        "source_id": str(uuid4()),
    }

    with pytest.raises(WorkflowDeferredError, match="ready to publish"):
        await service.publish_next(state, 8)
    assert repository.upload["status"] == "ready_to_publish"

    result = await service.publish_next(state, 9)

    assert result["publication_cursor"] == 1
    assert repository.upload["status"] == "published"
    assert youtube.public_calls == 1


@pytest.mark.asyncio
async def test_publication_is_not_recorded_when_youtube_keeps_video_private(
    tmp_path: Path,
) -> None:
    class PrivatePublicationYouTube(PublicationYouTube):
        async def make_public(self, *_args: object) -> Mapping[str, Any]:
            self.public_calls += 1
            return {"id": "video-1", "status": {"privacyStatus": "private"}}

    settings = youtube_settings(tmp_path)
    artifact = settings.work_root / "clips" / "final.mp4"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"final-video")
    record = publication_record(
        artifact.relative_to(settings.work_root).as_posix(),
        hashlib.sha256(artifact.read_bytes()).hexdigest(),
    )
    record.update({"status": "ready_to_publish", "youtube_video_id": "video-1"})
    repository = PublicationRepository(record)
    youtube = PrivatePublicationYouTube()
    service = PublishingService(
        settings,
        repository,  # type: ignore[arg-type]
        youtube=youtube,  # type: ignore[arg-type]
    )

    with pytest.raises(WorkflowUserActionRequiredError, match="did not make the video public"):
        await service.publish_next(
            {
                "workflow_run_id": str(record["workflow_run_id"]),
                "source_id": str(uuid4()),
            },
            10,
        )

    assert repository.upload["status"] == "user_action_required"
    assert repository.upload["response_metadata"]["privacyStatus"] == "private"
    assert repository.upload["response_metadata"]["resumeStatus"] == "publishing"
    assert "youtube_video_published" not in repository.events


@pytest.mark.asyncio
async def test_permanent_reconciliation_error_marks_upload_terminal(
    tmp_path: Path,
) -> None:
    class MissingVideoYouTube(PublicationYouTube):
        async def get_video(self, *_args: object) -> None:
            return None

    settings = youtube_settings(tmp_path)
    artifact = settings.work_root / "clips" / "final.mp4"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"final-video")
    record = publication_record(
        artifact.relative_to(settings.work_root).as_posix(),
        hashlib.sha256(artifact.read_bytes()).hexdigest(),
    )
    record.update({"status": "private_processing", "youtube_video_id": "video-1"})
    repository = PublicationRepository(record)
    service = PublishingService(
        settings,
        repository,  # type: ignore[arg-type]
        youtube=MissingVideoYouTube(),  # type: ignore[arg-type]
    )

    with pytest.raises(WorkflowUserActionRequiredError, match="can no longer be found"):
        await service.publish_next(
            {
                "workflow_run_id": str(record["workflow_run_id"]),
                "source_id": str(uuid4()),
            },
            12,
        )

    assert repository.upload["status"] == "user_action_required"
    assert repository.upload["response_metadata"]["resumeStatus"] == "private_processing"


@pytest.mark.asyncio
async def test_credential_error_requires_manual_retry_without_blocking_fifo(
    tmp_path: Path,
) -> None:
    class DisconnectedYouTube(PublicationYouTube):
        async def access_token(self) -> str:
            raise YouTubeCredentialError("Reconnect YouTube")

    settings = youtube_settings(tmp_path)
    artifact = settings.work_root / "clips" / "final.mp4"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"final-video")
    record = publication_record(
        artifact.relative_to(settings.work_root).as_posix(),
        hashlib.sha256(artifact.read_bytes()).hexdigest(),
    )
    repository = PublicationRepository(record)
    service = PublishingService(
        settings,
        repository,  # type: ignore[arg-type]
        youtube=DisconnectedYouTube(),  # type: ignore[arg-type]
    )

    with pytest.raises(WorkflowUserActionRequiredError, match="Reconnect YouTube"):
        await service.publish_next(
            {
                "workflow_run_id": str(record["workflow_run_id"]),
                "source_id": str(uuid4()),
            },
            13,
        )

    assert repository.upload["status"] == "user_action_required"
    assert repository.upload["response_metadata"]["resumeStatus"] == "ready"


@pytest.mark.asyncio
async def test_operator_retry_of_terminal_upload_is_not_blocked_by_fifo(
    tmp_path: Path,
) -> None:
    settings = youtube_settings(tmp_path)
    artifact = settings.work_root / "clips" / "final.mp4"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"final-video")
    record = publication_record(
        artifact.relative_to(settings.work_root).as_posix(),
        hashlib.sha256(artifact.read_bytes()).hexdigest(),
    )
    record.update(
        {
            "status": "user_action_required",
            "youtube_video_id": "video-1",
            "response_metadata": {"resumeStatus": "ready_to_publish"},
        }
    )
    repository = PublicationRepository(record)
    repository.oldest_id = uuid4()
    youtube = PublicationYouTube()
    service = PublishingService(
        settings,
        repository,  # type: ignore[arg-type]
        youtube=youtube,  # type: ignore[arg-type]
    )

    result = await service.publish_next(
        {
            "workflow_run_id": str(record["workflow_run_id"]),
            "source_id": str(uuid4()),
        },
        11,
    )

    assert result["publication_cursor"] == 1
    assert repository.upload["status"] == "published"


@pytest.mark.asyncio
async def test_skipped_upload_does_not_block_the_next_clip(tmp_path: Path) -> None:
    settings = youtube_settings(tmp_path)
    artifact = settings.work_root / "clips" / "final.mp4"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"final-video")
    checksum = hashlib.sha256(artifact.read_bytes()).hexdigest()
    first = publication_record(artifact.relative_to(settings.work_root).as_posix(), checksum)
    first["status"] = "skipped"
    second = publication_record(artifact.relative_to(settings.work_root).as_posix(), checksum)
    second["workflow_run_id"] = first["workflow_run_id"]

    class MultiPublicationRepository(PublicationRepository):
        def __init__(self) -> None:
            super().__init__(second)
            self.uploads = [first, second]
            self.oldest_id = second["id"]

        async def get_publication_queue(self, *_args: object) -> list[Mapping[str, Any]]:
            return [dict(upload) for upload in self.uploads]

        async def update_youtube_upload(self, **values: Any) -> None:
            target = next(upload for upload in self.uploads if upload["id"] == values["upload_id"])
            self.upload = target
            await super().update_youtube_upload(**values)

    repository = MultiPublicationRepository()
    service = PublishingService(
        settings,
        repository,  # type: ignore[arg-type]
        youtube=PublicationYouTube(),  # type: ignore[arg-type]
    )

    with pytest.raises(WorkflowDeferredError, match="processing the private upload"):
        await service.publish_next(
            {
                "workflow_run_id": str(first["workflow_run_id"]),
                "source_id": str(uuid4()),
            },
            15,
        )

    assert first["status"] == "skipped"
    assert second["status"] == "private_processing"
