from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from greenlight_workflow.config import Settings
from greenlight_workflow.main import create_app
from greenlight_workflow.repository import InvalidWorkflowTransitionError
from greenlight_workflow.runtime import (
    InvalidWorkflowConfigurationError,
    WorkflowRuntime,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["ok", "busy", "missing", "unauthorized"])
async def test_delete_source_runs_api(outcome):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from greenlight_workflow.repository import SourceNotFoundError

    runtime = FakeRuntime()
    source_id = uuid4()
    delete = AsyncMock(
        return_value={
            "sourceId": str(source_id),
            "deletedRuns": 2,
            "deletedClips": 34,
            "warning": None,
        }
    )
    if outcome == "busy":
        delete.side_effect = InvalidWorkflowTransitionError("Worker busy")
    elif outcome == "missing":
        delete.side_effect = SourceNotFoundError(str(source_id))
    runtime.source_reset = SimpleNamespace(delete_clips=delete)
    app = create_app(
        Settings(
            workflow_executor_enabled=False, workflow_service_token="test-token-for-source-reset"
        ),
        runtime,
    )
    async with app_client(app) as client:
        response = await client.delete(
            f"/v1/sources/{source_id}/runs",
            headers=(
                {}
                if outcome == "unauthorized"
                else {"x-greenlight-token": "test-token-for-source-reset"}
            ),
        )
    assert (
        response.status_code
        == {"ok": 200, "busy": 409, "missing": 404, "unauthorized": 401}[outcome]
    )
    if outcome == "unauthorized":
        delete.assert_not_awaited()
    else:
        delete.assert_awaited_once_with(source_id)
    if outcome == "ok":
        assert response.json()["deletedClips"] == 34


class FakeRepository:
    def __init__(self, healthy: bool = True) -> None:
        self.healthy = healthy
        self.created_configuration: dict[str, Any] | None = None
        self.source_page: tuple[int, int, str | None] | None = None
        self.run_page: tuple[int, int] | None = None
        self.run_creation_conflict = False

    async def ping(self) -> bool:
        return self.healthy

    async def get_configuration_snapshot(self, _revision: int) -> dict[str, Any]:
        return {"selection": {"model": "example"}}

    async def get_source(self, source_id: object) -> dict[str, Any]:
        now = datetime.now(UTC)
        return {
            "id": source_id,
            "content_hash": "a" * 64,
            "original_path": "talk.mp4",
            "file_size_bytes": 1_024,
            "modified_at": now,
            "technical_metadata": {},
            "status": "registered",
            "active_run_status": None,
            "ownership_acknowledged_at": now,
            "workflow_run_count": 0,
            "created_at": now,
            "updated_at": now,
        }

    async def list_source_runs(self, _source_id: object) -> list[dict[str, Any]]:
        return []

    async def list_sources(
        self,
        limit: int,
        offset: int,
        source_status: str | None = None,
    ) -> list[dict[str, Any]]:
        self.source_page = (limit, offset, source_status)
        return [await self.get_source(uuid4())]

    async def count_sources(self, source_status: str | None = None) -> int:
        return 1 if source_status == "registered" else 501

    async def list_runs(self, limit: int, offset: int) -> list[dict[str, Any]]:
        self.run_page = (limit, offset)
        return []

    async def count_runs(self) -> int:
        return 73

    async def list_open_runs(self) -> list[dict[str, Any]]:
        return []

    async def create_run(
        self,
        source_id: object,
        graph_version: str,
        config_revision: int,
        effective_configuration: dict[str, Any],
    ) -> dict[str, Any]:
        if self.run_creation_conflict:
            raise InvalidWorkflowTransitionError("Source already has an active workflow run")
        self.created_configuration = effective_configuration
        now = datetime.now(UTC)
        run_id = uuid4()
        return {
            "id": run_id,
            "source_id": source_id,
            "thread_id": f"workflow-{run_id}",
            "graph_version": graph_version,
            "config_revision": config_revision,
            "status": "runnable",
            "current_node": None,
            "attempt_count": 0,
            "requested_at": now,
            "ready_at": now,
            "started_at": None,
            "finished_at": None,
            "error": None,
        }

    async def skip_youtube_upload(self, _upload_id: object) -> dict[str, Any]:
        now = datetime.now(UTC)
        run_id = uuid4()
        return {
            "id": run_id,
            "source_id": uuid4(),
            "thread_id": f"workflow-{run_id}",
            "graph_version": "4.0.0",
            "config_revision": 1,
            "status": "runnable",
            "current_node": "publisher",
            "attempt_count": 1,
            "requested_at": now,
            "ready_at": now,
            "started_at": now,
            "finished_at": None,
            "error": None,
            "required_action": None,
        }


class FakeRuntime:
    def __init__(self, database_ready: bool = True) -> None:
        self.repository = FakeRepository(database_ready)
        self.database_ready = database_ready
        self.storage_healthy = database_ready
        self.last_error: str | None = None
        self.configuration_error: str | None = None
        self.validated_configuration: dict[str, Any] | None = None
        self.started = False
        self.readiness_checks = 0
        self.global_paused = False
        self.publishing = cast(
            Any,
            type(
                "Publishing",
                (),
                {
                    "youtube": type(
                        "YouTube",
                        (),
                        {
                            "connection_status": staticmethod(lambda: _youtube_connection_status()),
                            "begin_oauth": staticmethod(lambda: _youtube_oauth_start()),
                            "complete_oauth": staticmethod(
                                lambda code, state: _youtube_oauth_complete(code, state)
                            ),
                        },
                    )()
                },
            )(),
        )

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.started = False

    async def initialize_database(self) -> bool:
        self.readiness_checks += 1
        self.database_ready = self.storage_healthy
        return self.database_ready

    def status(self) -> dict[str, object]:
        return {
            "enabled": True,
            "running": self.started,
            "activeRunId": None,
            "lockHeld": False,
            "globalPaused": self.global_paused,
        }

    async def get_workflow_control(self) -> dict[str, Any]:
        now = datetime.now(UTC)
        return {
            "processing_paused": self.global_paused,
            "paused_at": now if self.global_paused else None,
            "updated_at": now,
        }

    async def set_global_pause(self, paused: bool) -> dict[str, Any]:
        self.global_paused = paused
        return await self.get_workflow_control()

    def materialize_configuration(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        defaults: dict[str, Any] = {
            "transcription": {
                "model": "large-v3",
                "language": None,
                "device": "auto",
                "computeType": "default",
                "beamSize": 5,
            },
            "selection": {
                "provider": "openai",
                "model": "gpt-5.6-luna",
                "promptRevision": "clip-selection-v1",
                "chunkSizeWords": 1_200,
                "chunkOverlapWords": 200,
                "minDurationMs": 15_000,
                "maxDurationMs": 180_000,
                "silenceGapMs": 700,
                "boundaryWindowWords": 12,
                "overlapThreshold": 0.85,
                "warningThreshold": 50,
                "hardCeiling": 200,
            },
            "rendering": {
                "framingMode": "center_crop",
                "sceneThreshold": 0.3,
                "faceSampleIntervalMs": 500,
                "captionPreset": "clean-lower-third-v1",
            },
        }
        for section_name, section_value in snapshot.items():
            if isinstance(section_value, dict) and section_name in defaults:
                defaults[section_name] = {**defaults[section_name], **section_value}
            else:
                defaults[section_name] = section_value
        return defaults

    def validate_configuration(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        configuration = self.materialize_configuration(snapshot)
        self.validated_configuration = configuration
        if self.configuration_error is not None:
            raise InvalidWorkflowConfigurationError(self.configuration_error)
        return configuration

    async def scan_sources(self) -> Any:
        class Summary:
            def as_dict(self) -> dict[str, object]:
                return {
                    "scanned": 0,
                    "registered": 0,
                    "existing": 0,
                    "skipped": 0,
                    "errors": [],
                }

        return Summary()

    async def sync_analytics(self) -> dict[str, Any]:
        return await _analytics_sync()

    async def cleanup_artifacts(
        self,
        *,
        confirm_deletion: bool,
        preview_token: str | None = None,
    ) -> Any:
        class Summary:
            def as_dict(self) -> dict[str, object]:
                return {
                    "deletionEnabled": False,
                    "dryRun": not confirm_deletion,
                    "retentionDays": 30,
                    "candidateRecords": 3,
                    "candidateFiles": 2,
                    "candidateBytes": 4_096,
                    "deletedFiles": 0,
                    "prunedRecords": 0,
                    "missingFiles": 0,
                    "errors": [],
                    "previewToken": "preview-token" if not confirm_deletion else None,
                }

        return Summary()


async def _youtube_connection_status() -> dict[str, Any]:
    return {
        "configured": True,
        "connected": True,
        "channelId": "channel-1",
        "channelTitle": "Test channel",
        "scopes": ["https://www.googleapis.com/auth/youtube"],
        "analyticsReady": False,
        "connectedAt": None,
    }


async def _youtube_oauth_start() -> str:
    return "https://accounts.google.com/o/oauth2/v2/auth?state=test"


async def _youtube_oauth_complete(code: str, state: str) -> dict[str, Any]:
    assert code == "code"
    assert state == "state"
    return await _youtube_connection_status()


async def _analytics_sync() -> dict[str, Any]:
    return {
        "publishedClips": 2,
        "synchronizedClips": 2,
        "retrievedAt": datetime.now(UTC),
    }


@asynccontextmanager
async def app_client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://127.0.0.1",
        ) as client:
            yield client


@pytest.mark.asyncio
async def test_health_endpoints_do_not_require_database_credentials() -> None:
    runtime = FakeRuntime()
    app = create_app(
        Settings(workflow_executor_enabled=False),
        cast(WorkflowRuntime, cast(Any, runtime)),
    )

    async with app_client(app) as client:
        live = await client.get("/health/live")
        ready = await client.get("/health/ready")

    assert live.status_code == 200
    assert live.json()["status"] == "ok"
    assert ready.status_code == 200
    assert ready.json()["database"] == "ok"


@pytest.mark.asyncio
async def test_global_pause_control_is_durable_through_the_internal_api() -> None:
    runtime = FakeRuntime()
    app = create_app(
        Settings(workflow_service_token=""),
        cast(WorkflowRuntime, cast(Any, runtime)),
    )

    async with app_client(app) as client:
        initial = await client.get("/v1/control")
        paused = await client.put(
            "/v1/control",
            json={"processingPaused": True},
        )

    assert initial.status_code == 200
    assert initial.json()["processingPaused"] is False
    assert paused.status_code == 200
    assert paused.json()["processingPaused"] is True
    assert runtime.global_paused is True


@pytest.mark.asyncio
async def test_terminal_publication_can_be_skipped_through_the_internal_api() -> None:
    runtime = FakeRuntime()
    app = create_app(
        Settings(workflow_service_token=""),
        cast(WorkflowRuntime, cast(Any, runtime)),
    )

    async with app_client(app) as client:
        response = await client.post(
            f"/v1/publications/{uuid4()}/actions",
            json={"action": "skip"},
        )

    assert response.status_code == 200
    assert response.json()["status"] == "runnable"
    assert response.json()["currentNode"] == "publisher"


@pytest.mark.asyncio
async def test_individual_publication_retry_does_not_resume_the_source_review() -> None:
    from unittest.mock import AsyncMock

    runtime = FakeRuntime()
    run = await runtime.repository.skip_youtube_upload(uuid4())
    run.update(graph_version="5.0.0", status="waiting_for_review", current_node="finalizer")
    retry = AsyncMock(return_value=run)
    runtime.repository.retry_youtube_upload = retry
    app = create_app(
        Settings(workflow_service_token=""),
        cast(WorkflowRuntime, cast(Any, runtime)),
    )
    upload_id = uuid4()
    async with app_client(app) as client:
        response = await client.post(
            f"/v1/publications/{upload_id}/actions", json={"action": "retry"}
        )
    assert response.status_code == 200
    assert response.json()["status"] == "waiting_for_review"
    retry.assert_awaited_once_with(upload_id)


@pytest.mark.asyncio
async def test_internal_routes_require_token_when_configured() -> None:
    runtime = FakeRuntime()
    app = create_app(
        Settings(workflow_service_token="a-secure-local-service-token"),
        cast(WorkflowRuntime, cast(Any, runtime)),
    )

    async with app_client(app) as client:
        response = await client.get("/v1/workflows")

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_empty_token_is_allowed_for_every_loopback_representation() -> None:
    for host in ("127.0.0.2", "0:0:0:0:0:0:0:1"):
        runtime = FakeRuntime()
        app = create_app(
            Settings(workflow_host=host, workflow_service_token=""),
            cast(WorkflowRuntime, cast(Any, runtime)),
        )

        async with app_client(app) as client:
            response = await client.post(
                "/v1/sources/scan",
                json={"ownershipAcknowledged": True},
            )

        assert response.status_code == 200


@pytest.mark.asyncio
async def test_tokenless_loopback_mode_rejects_dns_rebinding_headers() -> None:
    runtime = FakeRuntime()
    app = create_app(
        Settings(workflow_service_token=""),
        cast(WorkflowRuntime, cast(Any, runtime)),
    )

    async with app_client(app) as client:
        hostile_host = await client.post(
            "/v1/sources/scan",
            headers={"host": "attacker.example"},
            json={"ownershipAcknowledged": True},
        )
        hostile_origin = await client.post(
            "/v1/sources/scan",
            headers={"origin": "https://attacker.example"},
            json={"ownershipAcknowledged": True},
        )
        local_origin = await client.post(
            "/v1/sources/scan",
            headers={"origin": "http://localhost:3000"},
            json={"ownershipAcknowledged": True},
        )

    assert hostile_host.status_code == 421
    assert hostile_origin.status_code == 403
    assert local_origin.status_code == 200


@pytest.mark.asyncio
async def test_run_creation_persists_materialized_effective_configuration() -> None:
    runtime = FakeRuntime()
    app = create_app(
        Settings(workflow_service_token=""),
        cast(WorkflowRuntime, cast(Any, runtime)),
    )

    async with app_client(app) as client:
        response = await client.post(
            f"/v1/sources/{uuid4()}/runs",
            json={"configRevision": 1},
        )

    assert response.status_code == 201
    assert runtime.repository.created_configuration is not None
    assert runtime.repository.created_configuration["clipPolicyVersion"] == 2
    assert runtime.repository.created_configuration["mediaPolicyVersion"] == 2
    assert runtime.repository.created_configuration["framingPolicyVersion"] == 3
    assert runtime.repository.created_configuration["brandingPolicyVersion"] == 1
    assert runtime.repository.created_configuration["effectsPolicyVersion"] == 2
    assert runtime.repository.created_configuration["metadataPolicyVersion"] == 1
    assert runtime.repository.created_configuration["metadataModel"] == "gpt-5.6-luna"
    assert runtime.repository.created_configuration["selection"]["model"] == "example"
    assert runtime.repository.created_configuration["transcription"]["model"] == "large-v3"


@pytest.mark.asyncio
async def test_source_detail_endpoints_are_scoped_to_the_requested_source() -> None:
    runtime = FakeRuntime()
    app = create_app(
        Settings(workflow_service_token=""),
        cast(WorkflowRuntime, cast(Any, runtime)),
    )
    source_id = uuid4()

    async with app_client(app) as client:
        source = await client.get(f"/v1/sources/{source_id}")
        runs = await client.get(f"/v1/sources/{source_id}/runs")

    assert source.status_code == 200
    assert source.json()["id"] == str(source_id)
    assert runs.status_code == 200
    assert runs.json() == {"items": [], "total": 0}


@pytest.mark.asyncio
async def test_collection_endpoints_return_totals_and_honor_offsets() -> None:
    runtime = FakeRuntime()
    app = create_app(
        Settings(workflow_service_token=""),
        cast(WorkflowRuntime, cast(Any, runtime)),
    )

    async with app_client(app) as client:
        sources = await client.get("/v1/sources?limit=25&offset=200&status=registered")
        runs = await client.get("/v1/workflows?limit=10&offset=40")
        open_runs = await client.get("/v1/workflows/open")

    assert sources.status_code == 200
    assert sources.json()["total"] == 1
    assert runtime.repository.source_page == (25, 200, "registered")
    assert runs.status_code == 200
    assert runs.json() == {"items": [], "total": 73}
    assert runtime.repository.run_page == (10, 40)
    assert open_runs.status_code == 200
    assert open_runs.json() == {"items": [], "total": 0}


@pytest.mark.asyncio
async def test_run_creation_requires_an_explicit_configuration_revision() -> None:
    runtime = FakeRuntime()
    app = create_app(
        Settings(workflow_service_token=""),
        cast(WorkflowRuntime, cast(Any, runtime)),
    )

    async with app_client(app) as client:
        response = await client.post(f"/v1/sources/{uuid4()}/runs", json={})

    assert response.status_code == 422
    assert runtime.repository.created_configuration is None


@pytest.mark.asyncio
async def test_run_creation_reports_an_existing_active_run_as_a_conflict() -> None:
    runtime = FakeRuntime()
    runtime.repository.run_creation_conflict = True
    app = create_app(
        Settings(workflow_service_token=""),
        cast(WorkflowRuntime, cast(Any, runtime)),
    )

    async with app_client(app) as client:
        response = await client.post(
            f"/v1/sources/{uuid4()}/runs",
            json={"configRevision": 1},
        )

    assert response.status_code == 409
    assert response.json()["detail"] == "Source already has an active workflow run"


@pytest.mark.asyncio
async def test_configuration_defaults_reflect_workflow_runtime_settings() -> None:
    runtime = FakeRuntime()
    app = create_app(
        Settings(workflow_service_token=""),
        cast(WorkflowRuntime, cast(Any, runtime)),
    )

    async with app_client(app) as client:
        response = await client.get("/v1/configuration/defaults")

    assert response.status_code == 200
    assert response.json()["transcription"]["model"] == "large-v3"
    assert response.json()["transcription"]["provider"] == "faster-whisper"
    assert response.json()["selection"]["hardCeiling"] == 200
    assert response.json()["rendering"]["framingMode"] == "center_crop"


@pytest.mark.asyncio
async def test_configuration_validation_keeps_the_selected_transcription_provider() -> None:
    runtime = FakeRuntime()
    app = create_app(
        Settings(workflow_service_token=""),
        cast(WorkflowRuntime, cast(Any, runtime)),
    )
    configuration = runtime.materialize_configuration({})
    configuration["transcription"].update(provider="openai", model="whisper-1", localModel="turbo")
    async with app_client(app) as client:
        response = await client.post("/v1/configuration/validate", json=configuration)
    assert response.status_code == 200
    assert response.json()["transcription"]["provider"] == "openai"
    assert response.json()["transcription"]["localModel"] == "turbo"
    assert runtime.validated_configuration is not None
    assert runtime.validated_configuration["transcription"]["provider"] == "openai"


@pytest.mark.asyncio
async def test_configuration_validation_rejects_runtime_infeasible_settings() -> None:
    runtime = FakeRuntime()
    runtime.configuration_error = "Single-face tracking requires a model"
    app = create_app(
        Settings(workflow_service_token=""),
        cast(WorkflowRuntime, cast(Any, runtime)),
    )
    configuration = runtime.materialize_configuration({})
    configuration["rendering"]["framingMode"] = "single_face_tracking"

    async with app_client(app) as client:
        response = await client.post(
            "/v1/configuration/validate",
            json=configuration,
        )

    assert response.status_code == 409
    assert response.json()["detail"] == "Single-face tracking requires a model"


@pytest.mark.asyncio
async def test_run_creation_rejects_runtime_infeasible_snapshot() -> None:
    runtime = FakeRuntime()
    runtime.configuration_error = "Single-face tracking requires a model"
    app = create_app(
        Settings(workflow_service_token=""),
        cast(WorkflowRuntime, cast(Any, runtime)),
    )

    async with app_client(app) as client:
        response = await client.post(
            f"/v1/sources/{uuid4()}/runs",
            json={"configRevision": 1},
        )

    assert response.status_code == 409
    assert runtime.repository.created_configuration is None


@pytest.mark.asyncio
async def test_readiness_returns_service_unavailable_without_database() -> None:
    runtime = FakeRuntime(database_ready=False)
    runtime.last_error = "PostgreSQL is unavailable"
    app = create_app(
        Settings(workflow_executor_enabled=False),
        cast(WorkflowRuntime, cast(Any, runtime)),
    )

    async with app_client(app) as client:
        response = await client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["status"] == "unavailable"


@pytest.mark.asyncio
async def test_readiness_revalidates_storage_after_startup() -> None:
    runtime = FakeRuntime(database_ready=True)
    app = create_app(
        Settings(workflow_executor_enabled=False),
        cast(WorkflowRuntime, cast(Any, runtime)),
    )

    async with app_client(app) as client:
        assert (await client.get("/health/ready")).status_code == 200
        runtime.storage_healthy = False
        assert (await client.get("/health/ready")).status_code == 503

    assert runtime.readiness_checks == 2


@pytest.mark.asyncio
async def test_youtube_connection_and_oauth_routes_are_internal() -> None:
    runtime = FakeRuntime()
    app = create_app(
        Settings(workflow_service_token=""),
        cast(WorkflowRuntime, cast(Any, runtime)),
    )

    async with app_client(app) as client:
        connection = await client.get("/v1/youtube/connection")
        start = await client.post("/v1/youtube/oauth/start")
        callback = await client.post(
            "/v1/youtube/oauth/callback",
            json={"code": "code", "state": "state"},
        )

    assert connection.status_code == 200
    assert connection.json()["channelTitle"] == "Test channel"
    assert start.status_code == 200
    assert start.json()["authorizationUrl"].startswith("https://accounts.google.com/")
    assert callback.status_code == 200


@pytest.mark.asyncio
async def test_analytics_sync_is_explicit_and_internal() -> None:
    runtime = FakeRuntime()
    app = create_app(
        Settings(workflow_service_token=""),
        cast(WorkflowRuntime, cast(Any, runtime)),
    )

    async with app_client(app) as client:
        response = await client.post("/v1/analytics/sync", json={})

    assert response.status_code == 200
    assert response.json()["publishedClips"] == 2
    assert response.json()["synchronizedClips"] == 2


@pytest.mark.asyncio
async def test_artifact_cleanup_defaults_to_a_non_destructive_preview() -> None:
    runtime = FakeRuntime()
    app = create_app(
        Settings(workflow_service_token=""),
        cast(WorkflowRuntime, cast(Any, runtime)),
    )

    async with app_client(app) as client:
        response = await client.post(
            "/v1/maintenance/artifacts/cleanup",
            json={"confirmDeletion": False},
        )

    assert response.status_code == 200
    assert response.json()["dryRun"] is True
    assert response.json()["candidateFiles"] == 2
    assert response.json()["previewToken"] == "preview-token"


@pytest.mark.asyncio
async def test_scene_metadata_requires_auth_and_valid_inputs() -> None:
    from unittest.mock import AsyncMock

    from greenlight_workflow.scene_metadata import SceneMetadata, SceneMetadataError

    runtime = FakeRuntime()
    service = AsyncMock()
    service.generate.return_value = SceneMetadata(
        title="Live demo", description="The demo begins.", tags=["live demo"]
    )
    cast(Any, runtime).scene_metadata = service
    app = create_app(
        Settings(workflow_service_token="test-token"),
        cast(WorkflowRuntime, cast(Any, runtime)),
    )
    headers = {"x-greenlight-token": "test-token"}
    body = {"videoName": "Product Demo", "subtitles": "Open the queue."}
    async with app_client(app) as client:
        unauthorized = await client.post("/v1/scene-metadata", json=body)
        invalid = await client.post(
            "/v1/scene-metadata", headers=headers, json={**body, "subtitles": ""}
        )
        service.generate.assert_not_called()
        valid = await client.post("/v1/scene-metadata", headers=headers, json=body)
        service.generate.side_effect = SceneMetadataError("Generation unavailable")
        failed = await client.post("/v1/scene-metadata", headers=headers, json=body)
    assert unauthorized.status_code == 401
    assert invalid.status_code == 422
    assert valid.status_code == 200
    assert valid.json()["title"] == "Live demo"
    assert failed.status_code == 503
    assert failed.json()["detail"] == "Generation unavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["ok", "busy", "missing", "unavailable", "unauthorized"])
async def test_refresh_publication_availability_api(outcome):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from greenlight_workflow.availability import classify_video
    from greenlight_workflow.repository import RepositoryUnavailableError, WorkflowNotFoundError

    runtime = FakeRuntime()
    upload_id = uuid4()
    check = AsyncMock(return_value=[classify_video(None, datetime.now(UTC))])
    if outcome == "busy":
        check.side_effect = InvalidWorkflowTransitionError("Already checking")
    elif outcome == "missing":
        check.side_effect = WorkflowNotFoundError("Not found")
    elif outcome == "unavailable":
        check.side_effect = RepositoryUnavailableError("Unavailable")
    runtime.availability = SimpleNamespace(check_due=check)
    app = create_app(
        Settings(workflow_executor_enabled=False, workflow_service_token="test-token"), runtime
    )
    async with app_client(app) as client:
        response = await client.post(
            f"/v1/publications/{upload_id}/availability/refresh",
            headers={} if outcome == "unauthorized" else {"x-greenlight-token": "test-token"},
        )
    assert (
        response.status_code
        == {"ok": 200, "busy": 409, "missing": 404, "unavailable": 503, "unauthorized": 401}[
            outcome
        ]
    )
    if outcome == "unauthorized":
        check.assert_not_awaited()
    else:
        check.assert_awaited_once_with(upload_id)
    if outcome == "ok":
        assert response.json()["strikeStatus"] == "unknown"
