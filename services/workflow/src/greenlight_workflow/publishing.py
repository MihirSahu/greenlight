from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any
from uuid import UUID

import httpx
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from .artifact_store import ArtifactPathError, ArtifactStore
from .config import Settings
from .graph.state import WorkflowState
from .ingestion import sha256_file
from .repository import WorkflowRepository
from .workflow_errors import WorkflowDeferredError, WorkflowUserActionRequiredError
from .youtube import (
    CredentialCipher,
    YouTubeClient,
    YouTubeConfigurationError,
    YouTubeCredentialError,
    YouTubeRequestError,
)


class PublicationMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=100)
    description: str = Field(max_length=5_000)
    tags: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(max_length=50)
    categoryId: str = Field(pattern=r"^\d+$")
    madeForKids: bool
    containsSyntheticMedia: bool

    @field_validator("title", "description", mode="before")
    @classmethod
    def trim_text(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("tags", mode="before")
    @classmethod
    def trim_tags(cls, value: object) -> object:
        if isinstance(value, list):
            return [tag.strip() if isinstance(tag, str) else tag for tag in value]
        return value

    @model_validator(mode="after")
    def validate_youtube_limits(self) -> PublicationMetadata:
        if "<" in self.title or ">" in self.title:
            raise ValueError("YouTube titles cannot contain angle brackets")
        if "<" in self.description or ">" in self.description:
            raise ValueError("YouTube descriptions cannot contain angle brackets")
        if len(self.description.encode("utf-8")) > 5_000:
            raise ValueError("YouTube descriptions cannot exceed 5,000 UTF-8 bytes")
        tag_characters = sum(
            len(tag) + (2 if " " in tag else 0) + (1 if index else 0)
            for index, tag in enumerate(self.tags)
        )
        if tag_characters > 500:
            raise ValueError("YouTube tags cannot exceed 500 characters")
        return self


class PublishingService:
    def __init__(
        self,
        settings: Settings,
        repository: WorkflowRepository,
        youtube: YouTubeClient | None = None,
    ) -> None:
        self._settings = settings
        self._repository = repository
        self.youtube = youtube or YouTubeClient(settings, repository)
        self._store = ArtifactStore(settings.work_root)

    async def aclose(self) -> None:
        await self.youtube.aclose()

    async def publish_next(
        self,
        state: WorkflowState,
        execution_fence: int,
    ) -> WorkflowState:
        run_id = UUID(str(state["workflow_run_id"]))
        source_id = UUID(str(state["source_id"]))
        uploads = await self._repository.get_publication_queue(run_id, source_id, execution_fence)
        count = len(uploads)
        for upload in uploads:
            if upload["status"] in {"published", "skipped"}:
                continue
            if upload["status"] not in {"user_action_required", "failed"}:
                oldest = await self._repository.get_oldest_pending_upload_id()
                if oldest is not None and oldest != upload["id"]:
                    raise WorkflowDeferredError("Waiting for the FIFO publication backlog", 5)
            await self._process_upload(upload, run_id, source_id, execution_fence)
            refreshed = await self._repository.get_publication_queue(
                run_id, source_id, execution_fence
            )
            completed = sum(item["status"] in {"published", "skipped"} for item in refreshed)
            return {"publication_cursor": completed, "publication_count": count}
        return {"publication_cursor": count, "publication_count": count}

    async def _process_upload(
        self,
        upload: Mapping[str, Any],
        run_id: UUID,
        source_id: UUID,
        execution_fence: int,
    ) -> None:
        try:
            metadata = PublicationMetadata.model_validate(upload["publication_metadata"])
        except ValidationError as error:
            await self._fail(upload, run_id, source_id, execution_fence, str(error), permanent=True)
            raise WorkflowUserActionRequiredError(
                "The approved YouTube metadata is invalid"
            ) from error
        response_metadata = dict(upload.get("response_metadata") or {})
        try:
            path = self._store.resolve(str(upload["artifact_path"]))
            artifact_stat = path.stat()
            validation_matches = (
                response_metadata.get("validatedArtifactChecksum") == upload["artifact_checksum"]
                and response_metadata.get("validatedArtifactSize") == artifact_stat.st_size
                and response_metadata.get("validatedArtifactModifiedNs")
                == artifact_stat.st_mtime_ns
            )
            if not validation_matches:
                if await sha256_file(path) != upload["artifact_checksum"]:
                    raise ArtifactPathError("The final render checksum does not match")
                response_metadata.update(
                    {
                        "validatedArtifactChecksum": upload["artifact_checksum"],
                        "validatedArtifactSize": artifact_stat.st_size,
                        "validatedArtifactModifiedNs": artifact_stat.st_mtime_ns,
                    }
                )
        except (OSError, ArtifactPathError) as error:
            await self._fail(upload, run_id, source_id, execution_fence, str(error), permanent=True)
            raise WorkflowUserActionRequiredError(str(error)) from error

        status = str(upload["status"])
        if status in {"retryable", "user_action_required"}:
            resumable = upload.get("resumable_session_uri_ciphertext")
            video_id = upload.get("youtube_video_id")
            resume_status = response_metadata.get("resumeStatus")
            if isinstance(resume_status, str):
                status = resume_status
            elif isinstance(video_id, str) and video_id:
                status = "private_processing"
            elif isinstance(resumable, str) and resumable:
                status = "uploading"
            else:
                status = "ready"
        upload = {**upload, "status": status}
        failure_recorded = False
        try:
            token = await self.youtube.access_token()
            if status == "ready":
                session_uri = await self.youtube.create_upload_session(
                    token=token,
                    metadata=metadata.model_dump(),
                    file_size=path.stat().st_size,
                )
                encrypted = self._cipher().encrypt(session_uri)
                response_metadata.update(
                    {
                        "acknowledgedBytes": 0,
                        "fileSize": path.stat().st_size,
                        "chunkAttempted": False,
                    }
                )
                await self._update(
                    upload,
                    run_id,
                    source_id,
                    execution_fence,
                    status="uploading",
                    metadata=response_metadata,
                    session=encrypted,
                    event="youtube_upload_started",
                )
                upload = {
                    **upload,
                    "status": "uploading",
                    "resumable_session_uri_ciphertext": encrypted,
                }
                status = "uploading"

            if status in {"uploading", "retryable"}:
                await self._upload_chunk(
                    upload,
                    path,
                    run_id,
                    source_id,
                    execution_fence,
                    response_metadata,
                )
                return
            video_id = upload.get("youtube_video_id")
            if not isinstance(video_id, str) or not video_id:
                raise WorkflowUserActionRequiredError(
                    "The YouTube upload has no durable video identifier"
                )
            if status in {"private_processing", "publishing"}:
                video = await self.youtube.get_video(token, video_id)
                if video is None:
                    raise WorkflowUserActionRequiredError(
                        "The uploaded YouTube video can no longer be found"
                    )
                video_status = video.get("status")
                processing = video.get("processingDetails")
                privacy = (
                    video_status.get("privacyStatus") if isinstance(video_status, Mapping) else None
                )
                upload_status = (
                    video_status.get("uploadStatus") if isinstance(video_status, Mapping) else None
                )
                processing_status = (
                    processing.get("processingStatus") if isinstance(processing, Mapping) else None
                )
                response_metadata.update(
                    {
                        "privacyStatus": privacy,
                        "uploadStatus": upload_status,
                        "processingStatus": processing_status,
                    }
                )
                if privacy == "public":
                    await self._update(
                        upload,
                        run_id,
                        source_id,
                        execution_fence,
                        status="published",
                        metadata=response_metadata,
                        video_id=video_id,
                        event="youtube_video_published",
                        reconciled=True,
                        published=True,
                    )
                    return
                if upload_status in {"failed", "rejected", "deleted"} or processing_status in {
                    "failed",
                    "terminated",
                }:
                    message = "YouTube rejected or failed the private upload"
                    upload = {
                        **upload,
                        "status": status,
                        "response_metadata": response_metadata,
                    }
                    await self._fail(
                        upload,
                        run_id,
                        source_id,
                        execution_fence,
                        message,
                        permanent=True,
                    )
                    failure_recorded = True
                    raise WorkflowUserActionRequiredError(message)
                if processing_status != "succeeded" or upload_status != "processed":
                    await self._update(
                        upload,
                        run_id,
                        source_id,
                        execution_fence,
                        status="private_processing",
                        metadata=response_metadata,
                        video_id=video_id,
                        event="youtube_processing_reconciled",
                        reconciled=True,
                    )
                    raise WorkflowDeferredError(
                        "YouTube is still processing the private upload",
                        self._settings.youtube_processing_poll_seconds,
                    )
                await self._update(
                    upload,
                    run_id,
                    source_id,
                    execution_fence,
                    status="ready_to_publish",
                    metadata=response_metadata,
                    video_id=video_id,
                    event="youtube_video_ready_to_publish",
                    reconciled=True,
                )
                raise WorkflowDeferredError("YouTube upload is ready to publish", 1)

            if status == "ready_to_publish":
                await self._update(
                    upload,
                    run_id,
                    source_id,
                    execution_fence,
                    status="publishing",
                    metadata=response_metadata,
                    video_id=video_id,
                    event="youtube_publication_started",
                )
                status = "publishing"
                publication = await self.youtube.make_public(token, video_id, metadata.model_dump())
                publication_status = publication.get("status")
                privacy = (
                    publication_status.get("privacyStatus")
                    if isinstance(publication_status, Mapping)
                    else None
                )
                response_metadata["privacyStatus"] = privacy
                if privacy != "public":
                    message = (
                        "YouTube accepted the publication request but did not make the video "
                        "public; verify the API project's publication access"
                    )
                    upload = {
                        **upload,
                        "status": status,
                        "response_metadata": response_metadata,
                    }
                    await self._fail(
                        upload,
                        run_id,
                        source_id,
                        execution_fence,
                        message,
                        permanent=True,
                    )
                    failure_recorded = True
                    raise WorkflowUserActionRequiredError(message)
                await self._update(
                    upload,
                    run_id,
                    source_id,
                    execution_fence,
                    status="published",
                    metadata=response_metadata,
                    video_id=video_id,
                    event="youtube_video_published",
                    published=True,
                )
                return
            if status in {"user_action_required", "failed"}:
                raise WorkflowUserActionRequiredError(
                    str(upload.get("error") or "The YouTube upload needs operator attention")
                )
            raise WorkflowUserActionRequiredError(
                f"Unsupported YouTube publication state: {status}"
            )
        except WorkflowUserActionRequiredError as error:
            if not failure_recorded and status not in {"user_action_required", "failed"}:
                upload = {
                    **upload,
                    "status": status,
                    "response_metadata": response_metadata,
                }
                await self._fail(
                    upload,
                    run_id,
                    source_id,
                    execution_fence,
                    str(error),
                    permanent=True,
                )
            raise
        except (YouTubeConfigurationError, YouTubeCredentialError) as error:
            upload = {**upload, "response_metadata": response_metadata, "status": status}
            await self._fail(upload, run_id, source_id, execution_fence, str(error), permanent=True)
            raise WorkflowUserActionRequiredError(str(error)) from error
        except YouTubeRequestError as error:
            if error.retryable:
                response_metadata["retryCount"] = int(response_metadata.get("retryCount", 0)) + 1
            upload = {**upload, "response_metadata": response_metadata, "status": status}
            await self._fail(
                upload,
                run_id,
                source_id,
                execution_fence,
                str(error),
                permanent=not error.retryable,
            )
            if error.retryable:
                raise WorkflowDeferredError(
                    str(error),
                    max(
                        self._retry_delay(response_metadata),
                        error.retry_after_seconds or 0,
                    ),
                ) from error
            raise WorkflowUserActionRequiredError(str(error)) from error
        except httpx.RequestError as error:
            response_metadata["ambiguousRequest"] = True
            response_metadata["retryCount"] = int(response_metadata.get("retryCount", 0)) + 1
            upload = {**upload, "response_metadata": response_metadata, "status": status}
            await self._fail(
                upload,
                run_id,
                source_id,
                execution_fence,
                "The YouTube request did not return a definitive response",
                permanent=False,
            )
            raise WorkflowDeferredError(
                "The YouTube request will be reconciled before retrying",
                self._retry_delay(response_metadata),
            ) from error

    async def _upload_chunk(
        self,
        upload: Mapping[str, Any],
        path: Any,
        run_id: UUID,
        source_id: UUID,
        execution_fence: int,
        response_metadata: dict[str, Any],
    ) -> None:
        encrypted = upload.get("resumable_session_uri_ciphertext")
        if not isinstance(encrypted, str) or not encrypted:
            raise WorkflowUserActionRequiredError("The resumable YouTube upload URL is missing")
        session_uri = self._cipher().decrypt(encrypted)
        file_size = path.stat().st_size
        previous_offset = int(response_metadata.get("acknowledgedBytes", 0))
        query = await self.youtube.query_upload(session_uri, file_size)
        if query.status_code in {200, 201}:
            await self._record_uploaded(
                upload,
                run_id,
                source_id,
                execution_fence,
                response_metadata,
                query,
            )
            return
        if query.status_code == 404:
            if previous_offset == 0 and response_metadata.get("chunkAttempted") is not True:
                response_metadata.pop("ambiguousRequest", None)
                await self._update(
                    upload,
                    run_id,
                    source_id,
                    execution_fence,
                    status="ready",
                    metadata=response_metadata,
                    event="youtube_upload_session_expired",
                )
                raise WorkflowDeferredError(
                    "The unused upload session expired and will be replaced", 1
                )
            raise WorkflowUserActionRequiredError(
                "The resumable upload expired after an upload attempt; reconcile it manually"
            )
        acknowledged = self.youtube.acknowledged_bytes(query)
        if previous_offset > 0 and acknowledged == 0:
            raise WorkflowUserActionRequiredError(
                "YouTube did not report the previously acknowledged upload range"
            )
        offset = acknowledged
        response_metadata.pop("ambiguousRequest", None)
        response_metadata["chunkAttempted"] = True
        await self._update(
            upload,
            run_id,
            source_id,
            execution_fence,
            status="uploading",
            metadata=response_metadata,
            session=encrypted,
            event="youtube_upload_chunk_started",
            reconciled=True,
        )
        try:
            response = await self.youtube.upload_chunk(
                session_uri=session_uri,
                path=path,
                offset=offset,
                chunk_size=self._settings.youtube_upload_chunk_size_bytes,
                file_size=file_size,
            )
        except YouTubeRequestError as error:
            if error.status_code == 404 and offset == 0:
                raise WorkflowUserActionRequiredError(
                    "The resumable upload expired during an upload attempt; reconcile it manually"
                ) from error
            raise
        if response.status_code in {200, 201}:
            await self._record_uploaded(
                upload,
                run_id,
                source_id,
                execution_fence,
                response_metadata,
                response,
            )
            return
        acknowledged = self.youtube.acknowledged_bytes(response)
        if acknowledged == 0:
            response_metadata["ambiguousRequest"] = True
        response_metadata.update(
            {
                "acknowledgedBytes": acknowledged,
                "fileSize": file_size,
                "chunkAttempted": False,
            }
        )
        await self._update(
            upload,
            run_id,
            source_id,
            execution_fence,
            status="uploading",
            metadata=response_metadata,
            session=encrypted,
            event="youtube_upload_progressed",
            reconciled=True,
        )
        raise WorkflowDeferredError("The resumable upload has more chunks", 1)

    async def _record_uploaded(
        self,
        upload: Mapping[str, Any],
        run_id: UUID,
        source_id: UUID,
        execution_fence: int,
        response_metadata: dict[str, Any],
        response: Any,
    ) -> None:
        video_id = self.youtube.response_video_id(response)
        if video_id is None:
            raise WorkflowUserActionRequiredError(
                "YouTube completed the upload without returning a video ID"
            )
        response_metadata.update(
            {
                "acknowledgedBytes": response_metadata.get("fileSize", 0),
                "chunkAttempted": False,
                "videoId": video_id,
            }
        )
        await self._update(
            upload,
            run_id,
            source_id,
            execution_fence,
            status="private_processing",
            metadata=response_metadata,
            video_id=video_id,
            event="youtube_private_upload_completed",
        )
        raise WorkflowDeferredError(
            "YouTube is processing the private upload",
            self._settings.youtube_processing_poll_seconds,
        )

    def _cipher(self) -> CredentialCipher:
        return CredentialCipher(self._settings.youtube_credential_encryption_key.get_secret_value())

    @staticmethod
    def _retry_delay(response_metadata: Mapping[str, Any]) -> int:
        retry_count = max(1, int(response_metadata.get("retryCount", 1)))
        return min(5 * (2 ** min(retry_count - 1, 6)), 300)

    async def _update(
        self,
        upload: Mapping[str, Any],
        run_id: UUID,
        source_id: UUID,
        execution_fence: int,
        *,
        status: str,
        metadata: Mapping[str, Any],
        event: str,
        session: str | None = None,
        video_id: str | None = None,
        error: str | None = None,
        reconciled: bool = False,
        published: bool = False,
    ) -> None:
        await self._repository.update_youtube_upload(
            upload_id=UUID(str(upload["id"])),
            run_id=run_id,
            source_id=source_id,
            execution_fence=execution_fence,
            status=status,
            response_metadata=metadata,
            session_uri_ciphertext=session,
            youtube_video_id=video_id,
            error=error,
            reconciled=reconciled,
            published=published,
            event_type=event,
        )

    async def _fail(
        self,
        upload: Mapping[str, Any],
        run_id: UUID,
        source_id: UUID,
        execution_fence: int,
        error: str,
        *,
        permanent: bool,
    ) -> None:
        response_metadata = dict(upload.get("response_metadata") or {})
        response_metadata["resumeStatus"] = str(upload.get("status", "ready"))
        await self._update(
            upload,
            run_id,
            source_id,
            execution_fence,
            status="user_action_required" if permanent else "retryable",
            metadata=response_metadata,
            event="youtube_publication_failed",
            session=upload.get("resumable_session_uri_ciphertext"),
            video_id=upload.get("youtube_video_id"),
            error=error,
        )
