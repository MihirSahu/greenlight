import hmac
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, JSONResponse

from . import __version__
from .advisory_lock import AdvisoryLockConnectionLost
from .api_models import (
    AnalyticsSyncRequest,
    AnalyticsSyncResponse,
    ArtifactCleanupRequest,
    ArtifactCleanupResponse,
    CreateWorkflowRunRequest,
    HealthResponse,
    ProcessingConfigurationResponse,
    PublicationActionRequest,
    SourceListResponse,
    SourceResetResponse,
    SourceResponse,
    SourceScanRequest,
    SourceScanResponse,
    UpdateWorkflowControlRequest,
    WorkflowActionRequest,
    WorkflowControlResponse,
    WorkflowRunListResponse,
    WorkflowRunResponse,
    WorkflowStateResponse,
    YouTubeConnectionResponse,
    YouTubeOAuthCallbackRequest,
    YouTubeOAuthStartResponse,
)
from .artifact_store import ArtifactPathError
from .availability import ViewingAvailability
from .config import (
    Settings,
    get_settings,
    is_loopback_authority,
    is_loopback_host,
    is_loopback_origin,
)
from .graph import CURRENT_GRAPH_VERSION
from .ingestion import SourceValidationError
from .logging import configure_logging
from .media_process import MediaCommandError
from .repository import (
    ConfigurationSnapshotNotFoundError,
    InvalidWorkflowTransitionError,
    RepositoryUnavailableError,
    SourceNotFoundError,
    WorkflowNotFoundError,
    serialize_run,
    serialize_source,
)
from .retention import ArtifactCleanupDisabledError, ArtifactCleanupPreviewError
from .runtime import (
    InvalidWorkflowConfigurationError,
    WorkflowOperationBusy,
    WorkflowRuntime,
)
from .samples import SampleClipResponse, SampleRequest, SampleResponse
from .scene_metadata import SceneMetadata, SceneMetadataError, SceneMetadataRequest
from .youtube import (
    YouTubeConfigurationError,
    YouTubeCredentialError,
    YouTubeRequestError,
)


def create_app(
    settings: Settings | None = None,
    runtime: WorkflowRuntime | None = None,
) -> FastAPI:
    configured_settings = settings or get_settings()
    configure_logging(configured_settings.workflow_log_level)
    configured_runtime = runtime or WorkflowRuntime(configured_settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.runtime = configured_runtime
        await configured_runtime.start()
        try:
            yield
        finally:
            await configured_runtime.stop()

    app = FastAPI(
        title="Greenlight Workflow Service",
        version=__version__,
        docs_url="/internal/docs",
        openapi_url="/internal/openapi.json",
        lifespan=lifespan,
    )

    def get_runtime(request: Request) -> WorkflowRuntime:
        return request.app.state.runtime

    def require_internal_token(
        request: Request,
        x_greenlight_token: Annotated[str | None, Header()] = None,
    ) -> None:
        expected = configured_settings.workflow_service_token.get_secret_value()
        if not expected and is_loopback_host(configured_settings.workflow_host):
            if not is_loopback_authority(request.headers.get("host")):
                raise HTTPException(
                    status_code=status.HTTP_421_MISDIRECTED_REQUEST,
                    detail="Tokenless local access requires a loopback Host header",
                )
            if not is_loopback_origin(request.headers.get("origin")):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Tokenless local access requires a loopback Origin",
                )
            return
        if x_greenlight_token is None or not hmac.compare_digest(
            x_greenlight_token,
            expected,
        ):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)

    RuntimeDependency = Annotated[WorkflowRuntime, Depends(get_runtime)]

    @app.get("/v1/sources/{source_id}/sample-clips", dependencies=[Depends(require_internal_token)])
    async def sample_clips(
        source_id: UUID,
        runtime: RuntimeDependency,
        limit: int = Query(default=100, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        try:
            await runtime.repository.get_source(source_id)
            rows = await runtime.repository.list_sample_candidates(
                source_id, limit=limit, offset=offset
            )
            return {
                "items": [
                    SampleClipResponse(
                        id=row["id"],
                        start_ms=row["start_ms"],
                        end_ms=row["end_ms"],
                        title=(row["publication_metadata"] or {}).get("title") or "Untitled clip",
                        transcript_excerpt=row["transcript_excerpt"],
                    ).model_dump(by_alias=True)
                    for row in rows
                ],
                "total": rows[0]["total"] if rows else 0,
            }
        except SourceNotFoundError as error:
            raise HTTPException(404, "Source not found") from error
        except RepositoryUnavailableError as error:
            raise HTTPException(503, str(error)) from error

    @app.get("/v1/samples", dependencies=[Depends(require_internal_token)])
    async def list_samples(runtime: RuntimeDependency) -> dict[str, Any]:
        return {"items": [runtime.samples.public(job) for job in runtime.samples.list_jobs()[:50]]}

    @app.post(
        "/v1/samples",
        response_model=SampleResponse,
        status_code=202,
        dependencies=[Depends(require_internal_token)],
    )
    async def create_sample(body: SampleRequest, runtime: RuntimeDependency) -> dict[str, Any]:
        try:
            if not configured_settings.workflow_executor_enabled:
                raise HTTPException(409, "Enable WORKFLOW_EXECUTOR_ENABLED to generate samples")
            effective = runtime.validate_configuration(body.configuration)
            effective.update(
                clipPolicyVersion=2,
                mediaPolicyVersion=2,
                framingPolicyVersion=3,
                effectsPolicyVersion=2,
                metadataPolicyVersion=1,
                brandingPolicyVersion=1,
                metadataModel=configured_settings.metadata_model,
            )
            return await runtime.samples.create(body, effective)
        except SourceNotFoundError as error:
            raise HTTPException(404, "Source not found") from error
        except (ValueError, SourceValidationError, InvalidWorkflowConfigurationError) as error:
            raise HTTPException(400, str(error)) from error
        except (FileNotFoundError, ArtifactPathError) as error:
            raise HTTPException(404, "Previous sample not found") from error
        except RepositoryUnavailableError as error:
            raise HTTPException(503, str(error)) from error

    @app.get(
        "/v1/samples/{sample_id}",
        response_model=SampleResponse,
        dependencies=[Depends(require_internal_token)],
    )
    async def get_sample(sample_id: UUID, runtime: RuntimeDependency) -> dict[str, Any]:
        try:
            return runtime.samples.public(runtime.samples.read(sample_id))
        except (FileNotFoundError, ArtifactPathError) as error:
            raise HTTPException(404, "Sample not found") from error

    @app.get("/v1/samples/{sample_id}/video", dependencies=[Depends(require_internal_token)])
    async def sample_video(sample_id: UUID, runtime: RuntimeDependency) -> FileResponse:
        try:
            return FileResponse(
                await runtime.samples.video(sample_id),
                media_type="video/mp4",
                headers={"cache-control": "private, no-store"},
            )
        except (FileNotFoundError, ValueError, ArtifactPathError) as error:
            raise HTTPException(404, "Sample video unavailable") from error

    @app.delete("/v1/samples/{sample_id}", dependencies=[Depends(require_internal_token)])
    async def delete_sample(sample_id: UUID, runtime: RuntimeDependency) -> dict[str, bool]:
        try:
            runtime.samples.delete(sample_id)
            return {"deleted": True}
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        except (FileNotFoundError, ArtifactPathError) as error:
            raise HTTPException(404, "Sample not found") from error

    @app.get("/health/live", response_model=HealthResponse)
    async def liveness(runtime: RuntimeDependency) -> dict[str, Any]:
        return {
            "service": "workflow",
            "status": "ok",
            "version": __version__,
            "executor": runtime.status(),
        }

    @app.get("/health/ready", response_model=HealthResponse)
    async def readiness(runtime: RuntimeDependency) -> dict[str, Any] | JSONResponse:
        healthy = await runtime.initialize_database()
        payload = {
            "service": "workflow",
            "status": "ok" if healthy else "unavailable",
            "version": __version__,
            "database": "ok" if healthy else "unavailable",
            "executor": runtime.status(),
            "detail": runtime.last_error,
        }
        if not healthy:
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content=HealthResponse.model_validate(payload).model_dump(
                    by_alias=True,
                    mode="json",
                ),
            )
        return payload

    @app.post(
        "/v1/scene-metadata",
        response_model=SceneMetadata,
        dependencies=[Depends(require_internal_token)],
    )
    async def scene_metadata(
        body: SceneMetadataRequest, runtime: RuntimeDependency
    ) -> SceneMetadata:
        try:
            return await runtime.scene_metadata.generate(body)
        except SceneMetadataError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    @app.get(
        "/v1/configuration/defaults",
        response_model=ProcessingConfigurationResponse,
        dependencies=[Depends(require_internal_token)],
    )
    async def configuration_defaults(runtime: RuntimeDependency) -> dict[str, Any]:
        return runtime.materialize_configuration({})

    @app.post(
        "/v1/configuration/validate",
        response_model=ProcessingConfigurationResponse,
        dependencies=[Depends(require_internal_token)],
    )
    async def validate_configuration(
        request_body: ProcessingConfigurationResponse,
        runtime: RuntimeDependency,
    ) -> dict[str, Any]:
        try:
            return runtime.validate_configuration(request_body.model_dump(by_alias=True))
        except InvalidWorkflowConfigurationError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.get(
        "/v1/control",
        response_model=WorkflowControlResponse,
        dependencies=[Depends(require_internal_token)],
    )
    async def workflow_control(runtime: RuntimeDependency) -> Mapping[str, Any]:
        try:
            return await runtime.get_workflow_control()
        except RepositoryUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    @app.put(
        "/v1/control",
        response_model=WorkflowControlResponse,
        dependencies=[Depends(require_internal_token)],
    )
    async def update_workflow_control(
        request_body: UpdateWorkflowControlRequest,
        runtime: RuntimeDependency,
    ) -> Mapping[str, Any]:
        try:
            return await runtime.set_global_pause(request_body.processing_paused)
        except RepositoryUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    @app.get(
        "/v1/sources",
        response_model=SourceListResponse,
        dependencies=[Depends(require_internal_token)],
    )
    async def list_sources(
        runtime: RuntimeDependency,
        limit: int = 200,
        offset: int = 0,
        source_status: Annotated[
            Literal["registered", "processing", "completed", "failed"] | None,
            Query(alias="status"),
        ] = None,
    ) -> dict[str, Any]:
        try:
            records = await runtime.repository.list_sources(
                min(max(limit, 1), 500),
                max(offset, 0),
                source_status,
            )
            total = await runtime.repository.count_sources(source_status)
        except RepositoryUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        return {
            "items": [serialize_source(record) for record in records],
            "total": total,
        }

    @app.get(
        "/v1/sources/{source_id}",
        response_model=SourceResponse,
        dependencies=[Depends(require_internal_token)],
    )
    async def get_source(source_id: UUID, runtime: RuntimeDependency) -> dict[str, Any]:
        try:
            return serialize_source(await runtime.repository.get_source(source_id))
        except SourceNotFoundError as error:
            raise HTTPException(status_code=404, detail="Source not found") from error
        except RepositoryUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    @app.get(
        "/v1/sources/{source_id}/runs",
        response_model=WorkflowRunListResponse,
        dependencies=[Depends(require_internal_token)],
    )
    async def list_source_workflows(
        source_id: UUID,
        runtime: RuntimeDependency,
    ) -> dict[str, Any]:
        try:
            records = await runtime.repository.list_source_runs(source_id)
        except SourceNotFoundError as error:
            raise HTTPException(status_code=404, detail="Source not found") from error
        except RepositoryUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        return {
            "items": [serialize_run(record) for record in records],
            "total": len(records),
        }

    @app.delete(
        "/v1/sources/{source_id}/runs",
        response_model=SourceResetResponse,
        dependencies=[Depends(require_internal_token)],
    )
    async def delete_source_workflows(
        source_id: UUID, runtime: RuntimeDependency
    ) -> dict[str, object]:
        try:
            return await runtime.source_reset.delete_clips(source_id)
        except SourceNotFoundError as error:
            raise HTTPException(status_code=404, detail="Source not found") from error
        except InvalidWorkflowTransitionError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except RepositoryUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        except (OSError, ArtifactPathError, ValueError) as error:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Clip storage could not be safely cleared. "
                    "Check workflow storage permissions and retry."
                ),
            ) from error

    @app.get(
        "/v1/workflows",
        response_model=WorkflowRunListResponse,
        dependencies=[Depends(require_internal_token)],
    )
    async def list_workflows(
        runtime: RuntimeDependency,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        try:
            records = await runtime.repository.list_runs(
                min(max(limit, 1), 200),
                max(offset, 0),
            )
            total = await runtime.repository.count_runs()
        except RepositoryUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        return {
            "items": [serialize_run(record) for record in records],
            "total": total,
        }

    @app.get(
        "/v1/workflows/open",
        response_model=WorkflowRunListResponse,
        dependencies=[Depends(require_internal_token)],
    )
    async def list_open_workflows(runtime: RuntimeDependency) -> dict[str, Any]:
        try:
            records = await runtime.repository.list_open_runs()
        except RepositoryUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        return {
            "items": [serialize_run(record) for record in records],
            "total": len(records),
        }

    @app.get(
        "/v1/workflows/{run_id}",
        response_model=WorkflowRunResponse,
        dependencies=[Depends(require_internal_token)],
    )
    async def get_workflow(run_id: UUID, runtime: RuntimeDependency) -> dict[str, Any]:
        try:
            return serialize_run(await runtime.repository.get_run(run_id))
        except WorkflowNotFoundError as error:
            raise HTTPException(status_code=404, detail="Workflow not found") from error
        except RepositoryUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    @app.get(
        "/v1/workflows/{run_id}/state",
        response_model=WorkflowStateResponse,
        dependencies=[Depends(require_internal_token)],
    )
    async def get_workflow_state(
        run_id: UUID,
        runtime: RuntimeDependency,
    ) -> dict[str, Any]:
        try:
            run = await runtime.repository.get_run(run_id)
            return await runtime.inspect_state(run)
        except WorkflowNotFoundError as error:
            raise HTTPException(status_code=404, detail="Workflow not found") from error
        except (RepositoryUnavailableError, RuntimeError) as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    @app.post(
        "/v1/sources/{source_id}/runs",
        response_model=WorkflowRunResponse,
        status_code=201,
        dependencies=[Depends(require_internal_token)],
    )
    async def create_workflow(
        source_id: UUID,
        request_body: CreateWorkflowRunRequest,
        runtime: RuntimeDependency,
    ) -> dict[str, Any]:
        try:
            snapshot = await runtime.repository.get_configuration_snapshot(
                request_body.config_revision
            )
            effective_configuration = runtime.validate_configuration(snapshot)
            # Only new runs opt into the new clip policy. Never materialize it on resume.
            effective_configuration["clipPolicyVersion"] = 2
            effective_configuration["mediaPolicyVersion"] = 2
            effective_configuration["framingPolicyVersion"] = 3
            effective_configuration["effectsPolicyVersion"] = 2
            effective_configuration["metadataPolicyVersion"] = 1
            effective_configuration["metadataModel"] = configured_settings.metadata_model
            effective_configuration["brandingPolicyVersion"] = 1
            run = await runtime.repository.create_run(
                source_id,
                CURRENT_GRAPH_VERSION,
                request_body.config_revision,
                effective_configuration,
            )
            return serialize_run(run)
        except SourceNotFoundError as error:
            raise HTTPException(status_code=404, detail="Source not found") from error
        except ConfigurationSnapshotNotFoundError as error:
            raise HTTPException(
                status_code=409,
                detail="Configuration snapshot not found",
            ) from error
        except InvalidWorkflowTransitionError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except InvalidWorkflowConfigurationError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except RepositoryUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    @app.post(
        "/v1/workflows/{run_id}/actions",
        response_model=WorkflowRunResponse,
        dependencies=[Depends(require_internal_token)],
    )
    async def request_workflow_action(
        run_id: UUID,
        request_body: WorkflowActionRequest,
        runtime: RuntimeDependency,
    ) -> dict[str, Any]:
        try:
            return serialize_run(
                await runtime.repository.request_action(
                    run_id,
                    request_body.action,
                    candidate_hard_ceiling=request_body.candidate_hard_ceiling,
                )
            )
        except WorkflowNotFoundError as error:
            raise HTTPException(status_code=404, detail="Workflow not found") from error
        except InvalidWorkflowTransitionError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except RepositoryUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    @app.post(
        "/v1/publications/{upload_id}/availability/refresh",
        response_model=ViewingAvailability,
        dependencies=[Depends(require_internal_token)],
    )
    async def refresh_publication_availability(
        upload_id: UUID,
        runtime: RuntimeDependency,
    ) -> ViewingAvailability:
        try:
            return (await runtime.availability.check_due(upload_id))[0]
        except WorkflowNotFoundError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except InvalidWorkflowTransitionError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except RepositoryUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    @app.post(
        "/v1/publications/{upload_id}/actions",
        response_model=WorkflowRunResponse,
        dependencies=[Depends(require_internal_token)],
    )
    async def request_publication_action(
        upload_id: UUID,
        request_body: PublicationActionRequest,
        runtime: RuntimeDependency,
    ) -> dict[str, Any]:
        try:
            if request_body.action == "retry":
                return serialize_run(await runtime.repository.retry_youtube_upload(upload_id))
            return serialize_run(await runtime.repository.skip_youtube_upload(upload_id))
        except InvalidWorkflowTransitionError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except RepositoryUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    @app.post(
        "/v1/sources/scan",
        response_model=SourceScanResponse,
        dependencies=[Depends(require_internal_token)],
    )
    async def scan_sources(
        request_body: SourceScanRequest,
        runtime: RuntimeDependency,
    ) -> dict[str, object]:
        _ = request_body
        try:
            return (await runtime.scan_sources()).as_dict()
        except SourceValidationError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except RepositoryUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        except WorkflowOperationBusy as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except (AdvisoryLockConnectionLost, MediaCommandError) as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    @app.get(
        "/v1/youtube/connection",
        response_model=YouTubeConnectionResponse,
        dependencies=[Depends(require_internal_token)],
    )
    async def youtube_connection(runtime: RuntimeDependency) -> dict[str, Any]:
        try:
            return await runtime.publishing.youtube.connection_status()
        except RepositoryUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    @app.post(
        "/v1/analytics/sync",
        response_model=AnalyticsSyncResponse,
        dependencies=[Depends(require_internal_token)],
    )
    async def sync_analytics(
        request_body: AnalyticsSyncRequest,
        runtime: RuntimeDependency,
    ) -> dict[str, Any]:
        _ = request_body
        try:
            return await runtime.sync_analytics()
        except WorkflowOperationBusy as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except AdvisoryLockConnectionLost as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        except (YouTubeConfigurationError, YouTubeCredentialError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except YouTubeRequestError as error:
            code = 503 if error.retryable else 502
            headers = (
                {"Retry-After": str(error.retry_after_seconds)}
                if error.retry_after_seconds is not None
                else None
            )
            raise HTTPException(status_code=code, detail=str(error), headers=headers) from error
        except RepositoryUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    @app.post(
        "/v1/maintenance/artifacts/cleanup",
        response_model=ArtifactCleanupResponse,
        dependencies=[Depends(require_internal_token)],
    )
    async def cleanup_artifacts(
        request_body: ArtifactCleanupRequest,
        runtime: RuntimeDependency,
    ) -> dict[str, object]:
        try:
            result = await runtime.cleanup_artifacts(
                confirm_deletion=request_body.confirm_deletion,
                preview_token=request_body.preview_token,
            )
            return result.as_dict()
        except (
            ArtifactCleanupDisabledError,
            ArtifactCleanupPreviewError,
            WorkflowOperationBusy,
        ) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except (AdvisoryLockConnectionLost, RepositoryUnavailableError) as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    @app.post(
        "/v1/youtube/oauth/start",
        response_model=YouTubeOAuthStartResponse,
        dependencies=[Depends(require_internal_token)],
    )
    async def start_youtube_oauth(runtime: RuntimeDependency) -> dict[str, str]:
        try:
            return {"authorizationUrl": await runtime.publishing.youtube.begin_oauth()}
        except YouTubeConfigurationError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except RepositoryUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    @app.post(
        "/v1/youtube/oauth/callback",
        response_model=YouTubeConnectionResponse,
        dependencies=[Depends(require_internal_token)],
    )
    async def complete_youtube_oauth(
        request_body: YouTubeOAuthCallbackRequest,
        runtime: RuntimeDependency,
    ) -> dict[str, Any]:
        try:
            return await runtime.publishing.youtube.complete_oauth(
                request_body.code,
                request_body.state,
            )
        except (YouTubeCredentialError, InvalidWorkflowTransitionError) as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        except YouTubeRequestError as error:
            headers = (
                {"Retry-After": str(error.retry_after_seconds)}
                if error.retry_after_seconds is not None
                else None
            )
            raise HTTPException(status_code=503, detail=str(error), headers=headers) from error
        except YouTubeConfigurationError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except RepositoryUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    return app


app = create_app()
