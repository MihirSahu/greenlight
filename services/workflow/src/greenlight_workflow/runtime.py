from __future__ import annotations

import asyncio
from collections.abc import Mapping
from contextlib import suppress
from copy import deepcopy
from typing import Any
from uuid import UUID

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.types import Command
from psycopg import Error as PsycopgError

from .advisory_lock import AdvisoryLockConnectionLost, ExecutorAdvisoryLock
from .analytics import AnalyticsService
from .availability import AvailabilityService
from .checkpoint import CheckpointManager
from .config import Settings
from .graph import CURRENT_GRAPH_VERSION, GraphRegistry, WorkflowContext
from .individual_publications import process_individual_publication
from .ingestion import IngestionService, ScanSummary, SourceScanner, SourceValidationError
from .logging import get_logger
from .publishing import PublishingService
from .rendering import RenderingService
from .repository import (
    GlobalPauseActiveError,
    PauseRequestMonitor,
    RepositoryUnavailableError,
    WorkflowRepository,
    WorkflowRunRecord,
)
from .retention import ArtifactCleanupSummary, ArtifactRetentionService
from .samples import SampleService
from .scene_effects import validate_effect_settings, validate_visual_settings
from .scene_metadata import SceneMetadataService
from .selection import AnalysisRetryableError, AnalysisService
from .source_reset import SourceResetService
from .workflow_errors import WorkflowDeferredError, WorkflowUserActionRequiredError


class WorkflowPauseRequested(RuntimeError):
    pass


class WorkflowGlobalPauseRequested(RuntimeError):
    pass


class WorkflowOperationBusy(RuntimeError):
    pass


class InvalidWorkflowConfigurationError(ValueError):
    pass


class WorkflowRuntime:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.repository = WorkflowRepository(settings.database_url)
        self.ingestion = IngestionService(settings, self.repository)
        self.analysis = AnalysisService(settings, self.repository)
        self.scene_metadata = SceneMetadataService(settings)
        self.rendering = RenderingService(
            settings, self.repository, scene_metadata=self.scene_metadata
        )
        self.publishing = PublishingService(settings, self.repository)
        self.availability = AvailabilityService(self.repository, self.publishing.youtube)
        self.analytics = AnalyticsService(self.repository, self.publishing.youtube)
        self.retention = ArtifactRetentionService(settings, self.repository)
        self.source_reset = SourceResetService(settings, self.repository)
        self.scanner = SourceScanner(settings, self.repository)
        self.samples = SampleService(settings, self.repository)
        self.registry = GraphRegistry()
        self.checkpoints = CheckpointManager(
            settings.database_url,
            settings.langgraph_schema,
        )
        self.lock = ExecutorAdvisoryLock(
            settings.database_url,
            settings.workflow_advisory_lock_key,
        )
        self.running = False
        self.active_run_id: UUID | None = None
        self.database_ready = False
        self.global_paused = False
        self.last_error: str | None = None
        self._checkpointer: AsyncPostgresSaver | None = None
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._availability_task: asyncio.Task[None] | None = None
        self._log = get_logger().bind(component="workflow_runtime")

    async def start(self) -> None:
        if self._task is not None:
            return
        self._stop_event.clear()
        self.running = True
        self._task = asyncio.create_task(self._run_loop(), name="workflow-executor")
        self._availability_task = asyncio.create_task(
            self._availability_loop(),
            name="youtube-availability",
        )

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
        if self._availability_task is not None:
            self._availability_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._availability_task
            self._availability_task = None
        await self._reset_checkpoint_storage()
        await self.analysis.aclose()
        await self.publishing.aclose()
        self._task = None
        self.running = False

    async def initialize_database(self) -> bool:
        if not await self.repository.ping():
            self.database_ready = False
            self.last_error = "PostgreSQL is unavailable or domain migrations are missing"
            return False
        try:
            control = await self.repository.get_workflow_control()
        except RepositoryUnavailableError as error:
            await self._reset_checkpoint_storage()
            self.last_error = f"PostgreSQL workflow control initialization failed: {error}"
            self._log.warning("workflow_control_initialization_failed", error=str(error))
            return False
        self.global_paused = bool(control["processing_paused"])
        return await self._refresh_checkpoint_storage()

    async def _refresh_checkpoint_storage(self) -> bool:
        try:
            self._checkpointer = await self.checkpoints.connect()
        except Exception as error:
            self._checkpointer = None
            self.database_ready = False
            self.last_error = f"LangGraph checkpoint initialization failed: {error}"
            self._log.warning("checkpoint_initialization_failed", error=str(error))
            return False
        self.database_ready = True
        self.last_error = None
        return True

    async def inspect_state(self, run: WorkflowRunRecord) -> dict[str, Any]:
        if not await self._refresh_checkpoint_storage():
            raise RuntimeError(self.last_error or "Workflow runtime is unavailable")
        assert self._checkpointer is not None
        graph = self.registry.compile(run["graph_version"], self._checkpointer)
        snapshot = await graph.aget_state({"configurable": {"thread_id": run["thread_id"]}})
        return {
            "workflowRunId": str(run["id"]),
            "graphVersion": run["graph_version"],
            "next": list(snapshot.next),
            "checkpoint": snapshot.config.get("configurable", {}).get("checkpoint_id"),
            "values": dict(snapshot.values),
        }

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.settings.workflow_executor_enabled,
            "running": self.running,
            "activeRunId": str(self.active_run_id) if self.active_run_id else None,
            "lockHeld": self.lock.held,
            "globalPaused": self.global_paused,
        }

    async def get_workflow_control(self) -> Mapping[str, Any]:
        control = await self.repository.get_workflow_control()
        self.global_paused = bool(control["processing_paused"])
        return control

    async def set_global_pause(self, paused: bool) -> Mapping[str, Any]:
        control = await self.repository.set_global_pause(paused)
        self.global_paused = bool(control["processing_paused"])
        return control

    def materialize_configuration(self, snapshot: Mapping[str, Any]) -> dict[str, Any]:
        """Copy runtime defaults into the immutable effective configuration for a run."""

        effective = deepcopy(dict(snapshot))
        section = effective.get("transcription")
        transcription = dict(section) if isinstance(section, Mapping) else {}
        transcription.setdefault("provider", "faster-whisper")
        transcription.setdefault(
            "model",
            "whisper-1" if transcription["provider"] == "openai" else self.settings.whisper_model,
        )
        transcription.setdefault("language", self.settings.whisper_language)
        transcription.setdefault("device", self.settings.whisper_device)
        transcription.setdefault("computeType", self.settings.whisper_compute_type)
        transcription.setdefault("beamSize", self.settings.whisper_beam_size)
        effective["transcription"] = transcription
        section = effective.get("selection")
        selection = dict(section) if isinstance(section, Mapping) else {}
        selection.setdefault("provider", "openai")
        selection.setdefault("model", self.settings.selection_model)
        selection.setdefault("promptRevision", self.settings.selection_prompt_revision)
        selection.setdefault("chunkSizeWords", self.settings.selection_chunk_size_words)
        selection.setdefault("chunkOverlapWords", self.settings.selection_chunk_overlap_words)
        selection.setdefault("minDurationMs", self.settings.clip_min_duration_ms)
        selection.setdefault("maxDurationMs", self.settings.clip_max_duration_ms)
        selection.setdefault("silenceGapMs", self.settings.selection_silence_gap_ms)
        selection.setdefault("boundaryWindowWords", self.settings.selection_boundary_window_words)
        selection.setdefault("overlapThreshold", self.settings.selection_overlap_threshold)
        selection.setdefault("warningThreshold", self.settings.candidate_warning_threshold)
        selection.setdefault("hardCeiling", self.settings.candidate_hard_ceiling)
        effective["selection"] = selection
        section = effective.get("rendering")
        rendering = dict(section) if isinstance(section, Mapping) else {}
        rendering.setdefault("framingMode", self.settings.framing_mode)
        rendering.setdefault("centerCropScale", self.settings.center_crop_scale)
        rendering.setdefault("trailingFootageMs", self.settings.trailing_footage_ms)
        rendering.setdefault("sceneFlipProbability", self.settings.scene_flip_probability)
        rendering.setdefault("audioPitchSemitones", self.settings.audio_pitch_semitones)
        rendering.setdefault("overlayColor", self.settings.overlay_color)
        rendering.setdefault("overlayOpacity", self.settings.overlay_opacity)
        rendering.setdefault("colorFilter", self.settings.color_filter)
        rendering.setdefault("colorFilterStrength", self.settings.color_filter_strength)
        rendering.setdefault("titleBannerEnabled", self.settings.title_banner_enabled)
        rendering.setdefault("cherbiWatermarkEnabled", self.settings.cherbi_watermark_enabled)
        rendering.setdefault("sceneThreshold", self.settings.scene_threshold)
        rendering.setdefault("faceSampleIntervalMs", self.settings.face_sample_interval_ms)
        rendering.setdefault("captionPreset", "clean-lower-third-v1")
        effective["rendering"] = rendering
        return effective

    def validate_configuration(self, snapshot: Mapping[str, Any]) -> dict[str, Any]:
        """Materialize a snapshot and reject settings the current runtime cannot execute."""

        effective = self.materialize_configuration(snapshot)
        transcription = effective["transcription"]
        if not isinstance(transcription["provider"], str) or transcription["provider"] not in {
            "faster-whisper",
            "openai",
        }:
            raise InvalidWorkflowConfigurationError("The transcription provider is invalid")
        if transcription["provider"] == "openai":
            if transcription["model"] != "whisper-1":
                raise InvalidWorkflowConfigurationError(
                    "OpenAI transcription requires the whisper-1 model"
                )
            if not self.settings.openai_api_key.get_secret_value():
                raise InvalidWorkflowConfigurationError(
                    "OpenAI transcription requires OPENAI_API_KEY on the workflow service"
                )
        rendering = effective["rendering"]
        try:
            validate_effect_settings(rendering)
            rendering.update(validate_visual_settings(rendering))
            for key in ("titleBannerEnabled", "cherbiWatermarkEnabled"):
                if not isinstance(rendering[key], bool):
                    raise ValueError("Video branding toggles must be booleans")
        except ValueError as error:
            raise InvalidWorkflowConfigurationError(str(error)) from error
        scale = rendering["centerCropScale"]
        if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not 0.5 <= scale <= 1:
            raise InvalidWorkflowConfigurationError("Center crop zoom must be between 50% and 100%")
        if (
            isinstance(rendering, Mapping)
            and rendering.get("framingMode") == "single_face_tracking"
        ):
            model_path = self.settings.mediapipe_face_detector_model
            if model_path is None or not model_path.resolve().is_file():
                raise InvalidWorkflowConfigurationError(
                    "Single-face tracking requires an available MEDIAPIPE_FACE_DETECTOR_MODEL"
                )
        return effective

    async def scan_sources(self) -> ScanSummary:
        """Run explicit discovery under the same singleton lock as media work."""

        try:
            async with self.lock.acquire() as execution_fence:
                if execution_fence is None:
                    raise WorkflowOperationBusy("Another media-processing operation is active")
                lock_connection = self.lock.connection
                await self._prepare_lock_handoff(lock_connection)
                self.global_paused = await self.repository.is_global_paused(lock_connection)
                if self.global_paused:
                    raise WorkflowOperationBusy("Processing is globally paused")
                try:
                    await self.repository.claim_operation(
                        "source_scan",
                        execution_fence,
                        lock_connection,
                    )
                except GlobalPauseActiveError as error:
                    self.global_paused = True
                    raise WorkflowOperationBusy(str(error)) from error
                try:
                    result = await self.lock.run_guarded(self.scanner.scan())
                except AdvisoryLockConnectionLost:
                    raise
                except BaseException:
                    await self.lock.ensure_held()
                    await self.repository.clear_operation(
                        execution_fence,
                        lock_connection,
                    )
                    raise
                await self.lock.ensure_held()
                await self.repository.clear_operation(
                    execution_fence,
                    lock_connection,
                )
                return result
        except PsycopgError as error:
            raise RepositoryUnavailableError("PostgreSQL is unavailable") from error

    async def sync_analytics(self) -> dict[str, Any]:
        """Synchronize analytics under the global operation fence."""

        try:
            async with self.lock.acquire() as execution_fence:
                if execution_fence is None:
                    raise WorkflowOperationBusy("Another processing operation is active")
                lock_connection = self.lock.connection
                await self._prepare_lock_handoff(lock_connection)
                self.global_paused = await self.repository.is_global_paused(lock_connection)
                if self.global_paused:
                    raise WorkflowOperationBusy("Processing is globally paused")
                try:
                    await self.repository.claim_operation(
                        "analytics_sync",
                        execution_fence,
                        lock_connection,
                    )
                except GlobalPauseActiveError as error:
                    self.global_paused = True
                    raise WorkflowOperationBusy(str(error)) from error
                try:
                    result = await self.lock.run_guarded(self.analytics.sync())
                except AdvisoryLockConnectionLost:
                    raise
                except BaseException:
                    await self.lock.ensure_held()
                    await self.repository.clear_operation(
                        execution_fence,
                        lock_connection,
                    )
                    raise
                await self.lock.ensure_held()
                await self.repository.clear_operation(
                    execution_fence,
                    lock_connection,
                )
                return result
        except PsycopgError as error:
            raise RepositoryUnavailableError("PostgreSQL is unavailable") from error

    async def cleanup_artifacts(
        self,
        *,
        confirm_deletion: bool,
        preview_token: str | None = None,
    ) -> ArtifactCleanupSummary:
        """Preview or execute retention cleanup under the global operation fence."""

        try:
            async with self.lock.acquire() as execution_fence:
                if execution_fence is None:
                    raise WorkflowOperationBusy("Another processing operation is active")
                lock_connection = self.lock.connection
                await self._prepare_lock_handoff(lock_connection)
                self.global_paused = await self.repository.is_global_paused(lock_connection)
                if self.global_paused:
                    raise WorkflowOperationBusy("Processing is globally paused")
                try:
                    await self.repository.claim_operation(
                        "artifact_cleanup",
                        execution_fence,
                        lock_connection,
                    )
                except GlobalPauseActiveError as error:
                    self.global_paused = True
                    raise WorkflowOperationBusy(str(error)) from error
                try:
                    result = await self.lock.run_guarded(
                        self.retention.cleanup(
                            confirm_deletion=confirm_deletion,
                            preview_token=preview_token,
                            lock_connection=lock_connection,
                        )
                    )
                except AdvisoryLockConnectionLost:
                    raise
                except BaseException:
                    await self.lock.ensure_held()
                    await self.repository.clear_operation(
                        execution_fence,
                        lock_connection,
                    )
                    raise
                await self.lock.ensure_held()
                await self.repository.clear_operation(
                    execution_fence,
                    lock_connection,
                )
                return result
        except PsycopgError as error:
            raise RepositoryUnavailableError("PostgreSQL is unavailable") from error

    async def _availability_loop(self) -> None:
        # Independent of workflow completion and long-running rendering operations.
        while not self._stop_event.is_set():
            try:
                if (
                    self.database_ready
                    and self.settings.workflow_executor_enabled
                    and not await self.repository.is_global_paused()
                ):
                    await self.availability.check_due()
            except asyncio.CancelledError:
                raise
            except Exception:
                # Observation failures must never reset checkpoint storage or fail a run.
                self._log.exception("youtube_availability_check_failed")
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=30)
            except TimeoutError:
                pass

    async def _run_loop(self) -> None:
        self._log.info(
            "executor_started",
            enabled=self.settings.workflow_executor_enabled,
            graph_versions=self.registry.versions,
        )
        while not self._stop_event.is_set():
            try:
                if not self.database_ready and not await self.initialize_database():
                    await self._wait_for_next_poll()
                    continue
                if not self.settings.workflow_executor_enabled:
                    await self._wait_for_next_poll()
                    continue
                if not await self._run_one_if_available():
                    await self._wait_for_next_poll()
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self.last_error = str(error)
                self._log.exception("executor_iteration_failed", error=str(error))
                await self._reset_checkpoint_storage()
                await self._wait_for_next_poll()

    async def _run_one_if_available(self) -> bool:
        async with self.lock.acquire() as execution_fence:
            if execution_fence is None:
                return False

            lock_connection = self.lock.connection
            await self._prepare_lock_handoff(lock_connection)
            self.global_paused = await self.repository.is_global_paused(lock_connection)
            if self.global_paused:
                return False
            sample = self.samples.next_job()
            if sample is not None:
                await self.repository.claim_operation(
                    "sample_render", execution_fence, lock_connection
                )
                try:
                    await self.lock.run_guarded(
                        self.samples.run(sample, execution_fence, self.repository.is_global_paused)
                    )
                except AdvisoryLockConnectionLost:
                    raise
                except BaseException:
                    await self.lock.ensure_held()
                    await self.repository.clear_operation(execution_fence, lock_connection)
                    raise
                await self.lock.ensure_held()
                await self.repository.clear_operation(execution_fence, lock_connection)
                return True
            publication = await self.repository.claim_individual_publication(
                execution_fence, lock_connection
            )
            if publication is not None:
                await self.repository.claim_operation(
                    "individual_publication", execution_fence, lock_connection
                )
                try:
                    try:
                        await self.lock.run_guarded(
                            process_individual_publication(
                                self.settings,
                                publication,
                                self.publishing.youtube,
                                self.repository.is_global_paused,
                                self.rendering,
                            )
                        )
                    except WorkflowDeferredError as error:
                        await self.lock.ensure_held()
                        await self.repository.finish_individual_publication_step(
                            publication, delay=error.retry_after_seconds
                        )
                    except (AdvisoryLockConnectionLost, asyncio.CancelledError):
                        raise
                    except Exception as error:
                        await self.lock.ensure_held()
                        await self.repository.finish_individual_publication_step(
                            publication, status="user_action_required", error=str(error)
                        )
                    else:
                        await self.lock.ensure_held()
                        await self.repository.finish_individual_publication_step(publication)
                except AdvisoryLockConnectionLost:
                    raise
                except BaseException:
                    await self.lock.ensure_held()
                    await self.repository.clear_operation(execution_fence, lock_connection)
                    raise
                await self.repository.clear_operation(execution_fence, lock_connection)
                return True
            if not await self._refresh_checkpoint_storage():
                return False

            run = await self.repository.claim_next_runnable(
                execution_fence,
                lock_connection,
            )
            if run is None:
                return False

            self.active_run_id = run["id"]
            log = self._log.bind(
                workflow_run_id=str(run["id"]),
                source_id=str(run["source_id"]),
                graph_version=run["graph_version"],
                execution_fence=execution_fence,
            )
            log.info("workflow_claimed")
            try:
                snapshot = await self.lock.run_guarded(self._invoke_until_pause(run))
                current_node, checkpoint_id = self._snapshot_progress(snapshot)
                if snapshot.next:
                    interrupt_payload = self._interrupt_payload(snapshot)
                    if interrupt_payload.get("kind") == "review_required":
                        await self.repository.mark_waiting_for_review(
                            run,
                            lock_connection=lock_connection,
                            current_node=current_node,
                            checkpoint_id=checkpoint_id,
                        )
                    else:
                        required_action = (
                            "confirm_candidate_volume"
                            if interrupt_payload.get("kind") == "candidate_volume_confirmation"
                            else "retry"
                        )
                        await self.repository.mark_user_action_required(
                            run,
                            str(interrupt_payload.get("message", "Operator action is required")),
                            required_action=required_action,
                            lock_connection=lock_connection,
                            current_node=current_node,
                            checkpoint_id=checkpoint_id,
                        )
                else:
                    await self.repository.mark_completed(
                        run,
                        lock_connection=lock_connection,
                        current_node=current_node,
                        checkpoint_id=checkpoint_id,
                    )
            except WorkflowPauseRequested:
                snapshot = await self._get_snapshot(run)
                current_node, checkpoint_id = self._snapshot_progress(snapshot)
                await self.repository.mark_paused(
                    run,
                    lock_connection=lock_connection,
                    current_node=current_node,
                    checkpoint_id=checkpoint_id,
                )
                log.info("workflow_paused")
            except WorkflowGlobalPauseRequested:
                snapshot = await self._get_snapshot(run)
                current_node, checkpoint_id = self._snapshot_progress(snapshot)
                await self.repository.mark_globally_paused(
                    run,
                    lock_connection=lock_connection,
                    current_node=current_node,
                    checkpoint_id=checkpoint_id,
                )
                self.global_paused = await self.repository.is_global_paused(lock_connection)
                log.info("workflow_globally_paused")
            except AdvisoryLockConnectionLost as error:
                log.warning(
                    "workflow_abandoned_after_lock_loss",
                    error=str(error),
                )
            except asyncio.CancelledError:
                raise
            except SourceValidationError as error:
                log.error("workflow_validation_failed", error=str(error))
                current_node = run.get("current_node")
                checkpoint_id = None
                try:
                    snapshot = await self._get_snapshot(run)
                    current_node, checkpoint_id = self._snapshot_progress(snapshot)
                except Exception as snapshot_error:
                    log.warning(
                        "workflow_snapshot_unavailable_after_failure",
                        error=str(snapshot_error),
                    )
                try:
                    await self.repository.mark_failed(
                        run,
                        str(error),
                        lock_connection=lock_connection,
                        current_node=current_node,
                        checkpoint_id=checkpoint_id,
                    )
                finally:
                    await self._reset_checkpoint_storage()
            except WorkflowUserActionRequiredError as error:
                log.warning("workflow_user_action_required", error=str(error))
                current_node = run.get("current_node")
                checkpoint_id = None
                required_action = "retry"
                try:
                    snapshot = await self._get_snapshot(run)
                    current_node, checkpoint_id = self._snapshot_progress(snapshot)
                    if (
                        self._interrupt_payload(snapshot).get("kind")
                        == "candidate_volume_confirmation"
                    ):
                        required_action = "confirm_candidate_volume"
                except Exception as snapshot_error:
                    log.warning(
                        "workflow_snapshot_unavailable_after_user_action",
                        error=str(snapshot_error),
                    )
                await self.repository.mark_user_action_required(
                    run,
                    str(error),
                    required_action=required_action,
                    lock_connection=lock_connection,
                    current_node=current_node,
                    checkpoint_id=checkpoint_id,
                    # A retry may be servicing an error raised while a dynamic
                    # interrupt is being resumed. Preserve that Command payload
                    # until the node checkpoints past the interrupt.
                    clear_pending_resume=required_action != "retry",
                )
            except WorkflowDeferredError as error:
                current_node = run.get("current_node")
                checkpoint_id = None
                try:
                    snapshot = await self._get_snapshot(run)
                    current_node, checkpoint_id = self._snapshot_progress(snapshot)
                except Exception as snapshot_error:
                    log.warning(
                        "workflow_snapshot_unavailable_while_deferred",
                        error=str(snapshot_error),
                    )
                await self.repository.mark_deferred(
                    run,
                    str(error),
                    error.retry_after_seconds,
                    lock_connection=lock_connection,
                    current_node=current_node,
                    checkpoint_id=checkpoint_id,
                )
                log.info(
                    "workflow_deferred",
                    retry_after_seconds=error.retry_after_seconds,
                )
            except AnalysisRetryableError as error:
                current_node = run.get("current_node")
                checkpoint_id = None
                try:
                    snapshot = await self._get_snapshot(run)
                    current_node, checkpoint_id = self._snapshot_progress(snapshot)
                except Exception as snapshot_error:
                    log.warning(
                        "workflow_snapshot_unavailable_while_deferred",
                        error=str(snapshot_error),
                    )
                await self.repository.mark_deferred(
                    run,
                    str(error),
                    error.retry_after_seconds,
                    lock_connection=lock_connection,
                    current_node=current_node,
                    checkpoint_id=checkpoint_id,
                )
                log.info(
                    "workflow_analysis_deferred",
                    retry_after_seconds=error.retry_after_seconds,
                )
            except Exception as error:
                log.exception("workflow_execution_failed", error=str(error))
                current_node = run.get("current_node")
                checkpoint_id = None
                try:
                    snapshot = await self._get_snapshot(run)
                    current_node, checkpoint_id = self._snapshot_progress(snapshot)
                except Exception as snapshot_error:
                    log.warning(
                        "workflow_snapshot_unavailable_after_failure",
                        error=str(snapshot_error),
                    )
                try:
                    await self.repository.mark_retryable(
                        run,
                        str(error),
                        lock_connection=lock_connection,
                        current_node=current_node,
                        checkpoint_id=checkpoint_id,
                    )
                finally:
                    await self._reset_checkpoint_storage()
            finally:
                self.active_run_id = None
            return True

    async def _prepare_lock_handoff(self, lock_connection: Any) -> None:
        prior_owner_detected = await self.repository.has_running_runs(lock_connection)
        if not prior_owner_detected:
            prior_owner_detected = await self.repository.has_active_operation(lock_connection)
        if prior_owner_detected:
            await self.lock.wait_for_previous_owner()
        else:
            await self.lock.ensure_held()

        recovered = await self.repository.reconcile_abandoned_runs(lock_connection)
        if recovered:
            self._log.warning("abandoned_workflows_recovered", count=recovered)
        recovered_operations = await self.repository.reconcile_abandoned_operations(lock_connection)
        if recovered_operations:
            self._log.warning(
                "abandoned_media_operations_recovered",
                count=recovered_operations,
            )

    async def _invoke_until_pause(self, run: WorkflowRunRecord) -> Any:
        async with self.repository.pause_request_monitor(
            run["id"],
            run["execution_fence"],
        ) as pause_monitor:
            invocation_task = asyncio.create_task(self._invoke(run))
            pause_task = asyncio.create_task(self._wait_for_pause(pause_monitor))
            try:
                done, _ = await asyncio.wait(
                    {invocation_task, pause_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if pause_task in done:
                    pause_kind = await pause_task
                    invocation_task.cancel()
                    await asyncio.gather(invocation_task, return_exceptions=True)
                    if pause_kind == "global":
                        raise WorkflowGlobalPauseRequested
                    raise WorkflowPauseRequested
                pause_task.cancel()
                await asyncio.gather(pause_task, return_exceptions=True)
                current_pause_kind = await pause_monitor.request_kind()
                if current_pause_kind == "global":
                    raise WorkflowGlobalPauseRequested
                if current_pause_kind == "workflow":
                    raise WorkflowPauseRequested
                return await invocation_task
            finally:
                for task in (invocation_task, pause_task):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(invocation_task, pause_task, return_exceptions=True)

    async def _wait_for_pause(self, pause_monitor: PauseRequestMonitor) -> str:
        interval = min(0.25, self.settings.workflow_poll_interval_seconds)
        while True:
            pause_kind = await pause_monitor.request_kind()
            if pause_kind is not None:
                return pause_kind
            await asyncio.sleep(interval)

    async def _invoke(self, run: WorkflowRunRecord) -> Any:
        if self._checkpointer is None:
            raise RuntimeError("Checkpoint storage is not initialized")
        graph = self.registry.compile(run["graph_version"], self._checkpointer)
        config = self._graph_config(run)
        existing_snapshot = await graph.aget_state(config)
        config["recursion_limit"] = max(
            self.settings.workflow_recursion_limit,
            self._checkpoint_recursion_limit(existing_snapshot.values),
        )
        initial_state = {
            "workflow_run_id": str(run["id"]),
            "source_id": str(run["source_id"]),
            "graph_version": run["graph_version"],
            "config_revision": run["config_revision"],
            "transcript_chunk_cursor": 0,
            "transcript_chunk_count": 0,
            "selection_finalized": False,
            "candidate_volume_confirmed": False,
            "candidate_hard_ceiling": self.settings.candidate_hard_ceiling,
            "preview_candidate_cursor": 0,
            "preview_candidate_count": 0,
            "review_complete": False,
            "approved_clip_cursor": 0,
            "approved_clip_count": 0,
            "publication_cursor": 0,
            "publication_count": 0,
            "phase_trace": [],
        }
        pending_resume = run.get("pending_resume_payload")
        if not existing_snapshot.values:
            graph_input: dict[str, Any] | Command[Any] | None = initial_state
        elif pending_resume is not None and existing_snapshot.interrupts:
            graph_input = Command(resume=pending_resume)
        else:
            graph_input = None
        context = WorkflowContext(
            ingestion=self.ingestion,
            analysis=self.analysis,
            rendering=self.rendering,
            publishing=self.publishing,
            execution_fence=run["execution_fence"],
        )
        async for task_event in graph.astream(
            graph_input,
            config=config,
            context=context,
            stream_mode="tasks",
        ):
            if not isinstance(task_event, dict) or "input" not in task_event:
                continue
            node_name = task_event.get("name")
            if not isinstance(node_name, str) or not node_name:
                continue
            await self.repository.update_progress(
                run["id"],
                run["source_id"],
                run["execution_fence"],
                node_name,
            )
        return await graph.aget_state(config)

    async def _get_snapshot(self, run: WorkflowRunRecord) -> Any:
        if self._checkpointer is None:
            raise RuntimeError("Checkpoint storage is not initialized")
        graph = self.registry.compile(run["graph_version"], self._checkpointer)
        return await graph.aget_state(self._graph_config(run))

    def _graph_config(self, run: WorkflowRunRecord) -> dict[str, Any]:
        return {
            "configurable": {
                "thread_id": run["thread_id"],
                "execution_fence": run["execution_fence"],
            },
            "recursion_limit": self.settings.workflow_recursion_limit,
        }

    @staticmethod
    def _checkpoint_recursion_limit(values: Mapping[str, Any]) -> int:
        """Allow checkpointed, operator-approved loops to finish in one invocation."""

        def remaining(cursor_name: str, count_name: str) -> int:
            cursor = max(0, int(values.get(cursor_name, 0)))
            count = max(0, int(values.get(count_name, 0)))
            return max(0, count - cursor)

        transcript_steps = remaining("transcript_chunk_cursor", "transcript_chunk_count")
        preview_steps = remaining("preview_candidate_cursor", "preview_candidate_count")
        approved_steps = remaining("approved_clip_cursor", "approved_clip_count")
        publication_steps = remaining("publication_cursor", "publication_count")
        # Before review resumes, every preview candidate may still become an approved clip.
        possible_final_steps = max(
            approved_steps,
            max(0, int(values.get("preview_candidate_count", 0)))
            - max(0, int(values.get("approved_clip_cursor", 0))),
        )
        return transcript_steps + preview_steps + possible_final_steps + publication_steps + 32

    @staticmethod
    def _snapshot_progress(snapshot: Any) -> tuple[str | None, str | None]:
        next_nodes = list(snapshot.next)
        current_node = next_nodes[0] if next_nodes else snapshot.values.get("current_node")
        checkpoint_id = snapshot.config.get("configurable", {}).get("checkpoint_id")
        return current_node, checkpoint_id

    @staticmethod
    def _interrupt_payload(snapshot: Any) -> Mapping[str, Any]:
        for item in snapshot.interrupts:
            value = getattr(item, "value", None)
            if isinstance(value, Mapping):
                return value
        return {}

    async def _reset_checkpoint_storage(self) -> None:
        with suppress(Exception):
            await self.checkpoints.close()
        self._checkpointer = None
        self.database_ready = False

    async def _wait_for_next_poll(self) -> None:
        try:
            await asyncio.wait_for(
                self._stop_event.wait(),
                timeout=self.settings.workflow_poll_interval_seconds,
            )
        except TimeoutError:
            pass


def current_graph_version() -> str:
    return CURRENT_GRAPH_VERSION
