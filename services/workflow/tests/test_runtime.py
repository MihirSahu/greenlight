from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from psycopg import OperationalError
from pydantic import SecretStr

from greenlight_workflow.advisory_lock import AdvisoryLockConnectionLost
from greenlight_workflow.config import Settings
from greenlight_workflow.ingestion import SourceValidationError
from greenlight_workflow.repository import RepositoryUnavailableError
from greenlight_workflow.runtime import (
    InvalidWorkflowConfigurationError,
    WorkflowGlobalPauseRequested,
    WorkflowPauseRequested,
    WorkflowRuntime,
)
from greenlight_workflow.selection import AnalysisRetryableError
from greenlight_workflow.workflow_errors import (
    WorkflowDeferredError,
    WorkflowUserActionRequiredError,
)


class FakeSnapshot:
    def __init__(
        self,
        *,
        values: dict[str, Any] | None = None,
        next_nodes: tuple[str, ...] = (),
        interrupts: tuple[object, ...] = (),
        checkpoint_id: str | None = None,
    ) -> None:
        self.values = values or {}
        self.next = next_nodes
        self.interrupts = interrupts
        configurable = {"thread_id": "thread"}
        if checkpoint_id is not None:
            configurable["checkpoint_id"] = checkpoint_id
        self.config = {"configurable": configurable}


def test_runtime_rejects_face_tracking_without_detector_model(tmp_path: Path) -> None:
    settings = Settings(
        source_root=tmp_path / "sources",
        work_root=tmp_path / "work",
        output_root=tmp_path / "output",
        mediapipe_face_detector_model=None,
    )
    runtime = object.__new__(WorkflowRuntime)
    runtime.settings = settings

    with pytest.raises(InvalidWorkflowConfigurationError, match="requires an available"):
        runtime.validate_configuration({"rendering": {"framingMode": "single_face_tracking"}})


class FakeGraph:
    def __init__(
        self,
        before: FakeSnapshot,
        after: FakeSnapshot,
        task_names: tuple[str, ...] = (),
    ) -> None:
        self.before = before
        self.after = after
        self.inputs: list[object] = []
        self.configs: list[object] = []
        self.contexts: list[object] = []
        self.task_names = task_names
        self._state_reads = 0

    async def aget_state(self, _config: object) -> FakeSnapshot:
        self._state_reads += 1
        return self.before if self._state_reads == 1 else self.after

    async def ainvoke(
        self,
        graph_input: object,
        *,
        config: object,
        context: object,
    ) -> None:
        self.inputs.append(graph_input)
        self.configs.append(config)
        self.contexts.append(context)

    async def astream(
        self,
        graph_input: object,
        *,
        config: object,
        context: object,
        stream_mode: object,
    ) -> Any:
        self.inputs.append(graph_input)
        self.configs.append(config)
        self.contexts.append(context)
        assert stream_mode == "tasks"
        for name in self.task_names:
            yield {"id": name, "name": name, "input": {}}
            yield {"id": name, "name": name, "result": {}, "error": None}


class FakeRegistry:
    def __init__(self, graph: FakeGraph) -> None:
        self.graph = graph

    def compile(self, _version: str, _checkpointer: object) -> FakeGraph:
        return self.graph


class FakeCheckpointManager:
    def __init__(
        self,
        *,
        error: Exception | None = None,
        events: list[str] | None = None,
    ) -> None:
        self.error = error
        self.events = events
        self.connect_calls = 0

    async def connect(self) -> object:
        self.connect_calls += 1
        if self.events is not None:
            self.events.append("checkpoint")
        if self.error is not None:
            raise self.error
        return object()

    async def close(self) -> None:
        return None


class FailingControlRepository:
    async def ping(self) -> bool:
        return True

    async def get_workflow_control(self) -> dict[str, Any]:
        raise RepositoryUnavailableError("workflow_controls is unavailable")


def workflow_run() -> dict[str, Any]:
    run_id = uuid4()
    return {
        "id": run_id,
        "source_id": uuid4(),
        "thread_id": f"workflow-{run_id}",
        "graph_version": "1.0.0",
        "config_revision": 1,
        "execution_fence": 101,
        "pending_resume_payload": None,
    }


def test_run_configuration_materializes_runtime_defaults_once() -> None:
    runtime = WorkflowRuntime(
        Settings(
            workflow_executor_enabled=False,
            whisper_model="turbo",
            whisper_language="en",
        )
    )
    snapshot: dict[str, Any] = {"selection": {"model": "example"}}

    effective = runtime.materialize_configuration(snapshot)

    assert effective["transcription"]["model"] == "turbo"
    assert effective["transcription"]["provider"] == "faster-whisper"
    assert effective["transcription"]["language"] == "en"
    assert effective["selection"]["model"] == "example"
    assert effective["selection"]["hardCeiling"] == 200
    assert effective["rendering"]["framingMode"] == "fit_blur"
    assert "transcription" not in snapshot
    assert "clipPolicyVersion" not in effective
    assert "framingPolicyVersion" not in effective
    assert effective["rendering"]["trailingFootageMs"] == 1500
    assert effective["rendering"]["centerCropScale"] == 0.75
    assert "effectsPolicyVersion" not in effective
    assert effective["rendering"]["sceneFlipProbability"] == 0
    assert effective["rendering"]["audioPitchSemitones"] == 0
    assert effective["rendering"]["overlayOpacity"] == 0
    assert effective["rendering"]["colorFilter"] == "none"


def test_effects_settings_are_validated_and_frozen_without_media_work(monkeypatch) -> None:
    from greenlight_workflow import scene_effects

    def forbidden(*args, **kwargs):
        raise AssertionError("Settings validation must not start scene analysis")

    monkeypatch.setattr(scene_effects, "source_scene_map", forbidden)
    runtime = WorkflowRuntime(Settings(_env_file=None))
    snapshot = {"rendering": {"sceneFlipProbability": 50, "audioPitchSemitones": -1.5}}
    effective = runtime.validate_configuration(snapshot)
    snapshot["rendering"]["sceneFlipProbability"] = 0
    assert effective["rendering"]["sceneFlipProbability"] == 50
    assert effective["rendering"]["audioPitchSemitones"] == -1.5
    for probability in [-1, 101, 2.5, True, "50"]:
        with pytest.raises(InvalidWorkflowConfigurationError, match="probability"):
            runtime.validate_configuration({"rendering": {"sceneFlipProbability": probability}})
    for pitch in [-3.5, 3.5, 0.1, True, float("nan")]:
        with pytest.raises(InvalidWorkflowConfigurationError, match="pitch"):
            runtime.validate_configuration({"rendering": {"audioPitchSemitones": pitch}})


def test_visual_settings_are_validated_and_frozen() -> None:
    runtime = WorkflowRuntime(Settings(_env_file=None))
    snapshot = {
        "rendering": {
            "overlayColor": "#ab1234",
            "overlayOpacity": 20,
            "colorFilter": "vivid",
            "colorFilterStrength": 75,
        }
    }
    effective = runtime.validate_configuration(snapshot)
    snapshot["rendering"]["overlayOpacity"] = 0
    assert effective["rendering"]["overlayOpacity"] == 20
    assert effective["rendering"]["overlayColor"] == "#AB1234"
    assert effective["rendering"]["colorFilterStrength"] == 75
    for visual in [
        {"overlayColor": "#fff"},
        {"overlayColor": "red,negate"},
        {"overlayOpacity": 51},
        {"overlayOpacity": True},
        {"colorFilter": "invalid"},
        {"colorFilter": []},
        {"colorFilterStrength": float("nan")},
        {"colorFilterStrength": 100.5},
    ]:
        with pytest.raises(InvalidWorkflowConfigurationError):
            runtime.validate_configuration({"rendering": visual})


def test_center_crop_zoom_is_materialized_validated_and_frozen() -> None:
    runtime = WorkflowRuntime(Settings(_env_file=None, center_crop_scale=0.6))
    snapshot = {"rendering": {"framingMode": "center_crop", "centerCropScale": 0.82}}
    effective = runtime.validate_configuration(snapshot)
    snapshot["rendering"]["centerCropScale"] = 0.5
    assert effective["rendering"]["centerCropScale"] == 0.82
    assert runtime.validate_configuration({})["rendering"]["centerCropScale"] == 0.6
    for scale in [0.49, 1.01, True, "bad", float("nan")]:
        with pytest.raises(InvalidWorkflowConfigurationError, match="zoom"):
            runtime.validate_configuration({"rendering": {"centerCropScale": scale}})


def test_openai_transcription_validation_and_immutable_provider() -> None:
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False, openai_api_key="test-key"))
    snapshot: dict[str, Any] = {"transcription": {"provider": "openai"}}
    effective = runtime.validate_configuration(snapshot)
    assert effective["transcription"]["model"] == "whisper-1"
    assert snapshot == {"transcription": {"provider": "openai"}}
    snapshot["transcription"]["provider"] = "faster-whisper"
    assert effective["transcription"]["provider"] == "openai"

    with pytest.raises(InvalidWorkflowConfigurationError, match="whisper-1"):
        runtime.validate_configuration(
            {"transcription": {"provider": "openai", "model": "large-v3"}}
        )
    with pytest.raises(InvalidWorkflowConfigurationError, match="provider"):
        runtime.validate_configuration({"transcription": {"provider": "unknown"}})

    runtime.settings.openai_api_key = SecretStr("")
    with pytest.raises(InvalidWorkflowConfigurationError, match="OPENAI_API_KEY"):
        runtime.validate_configuration({"transcription": {"provider": "openai"}})


@pytest.mark.asyncio
async def test_state_inspection_revalidates_a_cached_checkpoint_connection() -> None:
    graph = FakeGraph(FakeSnapshot(values={"current_node": "transcriber"}), FakeSnapshot())
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    runtime.registry = cast(Any, FakeRegistry(graph))
    runtime._checkpointer = cast(Any, object())
    checkpoints = FakeCheckpointManager()
    runtime.checkpoints = cast(Any, checkpoints)

    state = await runtime.inspect_state(workflow_run())

    assert checkpoints.connect_calls == 1
    assert state["values"] == {"current_node": "transcriber"}


@pytest.mark.asyncio
async def test_control_read_failure_reports_database_not_ready() -> None:
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    checkpoints = FakeCheckpointManager()
    runtime.repository = cast(Any, FailingControlRepository())
    runtime.checkpoints = cast(Any, checkpoints)
    runtime._checkpointer = cast(Any, object())
    runtime.database_ready = True

    healthy = await runtime.initialize_database()

    assert healthy is False
    assert runtime.database_ready is False
    assert runtime._checkpointer is None
    assert checkpoints.connect_calls == 0
    assert runtime.last_error == (
        "PostgreSQL workflow control initialization failed: workflow_controls is unavailable"
    )


@pytest.mark.asyncio
async def test_existing_thread_resumes_without_replacing_checkpoint_state() -> None:
    graph = FakeGraph(
        FakeSnapshot(values={"current_node": "transcriber"}, checkpoint_id="before"),
        FakeSnapshot(values={"current_node": "analyzer"}, checkpoint_id="after"),
    )
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    runtime.registry = cast(Any, FakeRegistry(graph))
    runtime._checkpointer = cast(Any, object())

    await runtime._invoke(workflow_run())

    assert graph.inputs == [None]


@pytest.mark.asyncio
async def test_new_thread_receives_initial_state() -> None:
    graph = FakeGraph(
        FakeSnapshot(),
        FakeSnapshot(values={"current_node": "finalizer"}, checkpoint_id="after"),
    )
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    runtime.registry = cast(Any, FakeRegistry(graph))
    runtime._checkpointer = cast(Any, object())
    run = workflow_run()

    await runtime._invoke(run)

    assert len(graph.inputs) == 1
    assert isinstance(graph.inputs[0], dict)
    assert graph.inputs[0]["workflow_run_id"] == str(run["id"])
    assert "execution_fence" not in graph.inputs[0]
    assert graph.configs == [
        {
            "configurable": {
                "thread_id": run["thread_id"],
                "execution_fence": 101,
            },
            "recursion_limit": 1_000,
        }
    ]


@pytest.mark.asyncio
async def test_pending_review_payload_resumes_active_interrupt() -> None:
    graph = FakeGraph(
        FakeSnapshot(
            values={"current_node": "finalizer"},
            next_nodes=("finalizer",),
            interrupts=(object(),),
            checkpoint_id="before",
        ),
        FakeSnapshot(values={"current_node": "publisher"}, checkpoint_id="after"),
    )
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    runtime.registry = cast(Any, FakeRegistry(graph))
    runtime._checkpointer = cast(Any, object())
    run = workflow_run()
    run["pending_resume_payload"] = {"reviewComplete": True}

    await runtime._invoke(run)

    assert len(graph.inputs) == 1
    assert isinstance(graph.inputs[0], Command)
    assert graph.inputs[0].resume == {"reviewComplete": True}


@pytest.mark.asyncio
async def test_checkpointed_candidate_count_expands_the_graph_recursion_limit() -> None:
    graph = FakeGraph(
        FakeSnapshot(
            values={
                "current_node": "previewer",
                "preview_candidate_cursor": 25,
                "preview_candidate_count": 12_000,
                "approved_clip_cursor": 0,
                "approved_clip_count": 0,
            },
            checkpoint_id="before",
        ),
        FakeSnapshot(values={"current_node": "finalizer"}, checkpoint_id="after"),
    )
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    runtime.registry = cast(Any, FakeRegistry(graph))
    runtime._checkpointer = cast(Any, object())

    await runtime._invoke(workflow_run())

    config = cast(dict[str, Any], graph.configs[0])
    assert config["recursion_limit"] > 12_000


@pytest.mark.asyncio
async def test_applied_review_payload_is_not_replayed_without_an_interrupt() -> None:
    graph = FakeGraph(
        FakeSnapshot(values={"current_node": "publisher"}, checkpoint_id="before"),
        FakeSnapshot(values={"current_node": "publisher"}, checkpoint_id="after"),
    )
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    runtime.registry = cast(Any, FakeRegistry(graph))
    runtime._checkpointer = cast(Any, object())
    run = workflow_run()
    run["pending_resume_payload"] = {"reviewComplete": True}

    await runtime._invoke(run)

    assert graph.inputs == [None]


class ProgressRepository:
    def __init__(self) -> None:
        self.updates: list[tuple[object, object, int, str]] = []

    async def update_progress(
        self,
        run_id: object,
        source_id: object,
        execution_fence: int,
        current_node: str,
    ) -> None:
        self.updates.append((run_id, source_id, execution_fence, current_node))


@pytest.mark.asyncio
async def test_task_start_events_persist_live_node_progress() -> None:
    graph = FakeGraph(
        FakeSnapshot(),
        FakeSnapshot(values={"current_node": "transcriber"}),
        task_names=("prober", "transcriber"),
    )
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    runtime.registry = cast(Any, FakeRegistry(graph))
    runtime._checkpointer = cast(Any, object())
    repository = ProgressRepository()
    runtime.repository = cast(Any, repository)
    run = workflow_run()

    await runtime._invoke(run)

    assert [update[3] for update in repository.updates] == ["prober", "transcriber"]
    assert all(update[2] == 101 for update in repository.updates)


@pytest.mark.asyncio
async def test_runtime_resumes_real_graph_from_review_to_completion() -> None:
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    runtime._checkpointer = cast(Any, InMemorySaver())
    repository = ProgressRepository()
    runtime.repository = cast(Any, repository)
    run = workflow_run()

    interrupted = await runtime._invoke(run)

    assert interrupted.next == ("finalizer",)
    assert interrupted.interrupts
    assert "execution_fence" not in interrupted.values
    assert [update[3] for update in repository.updates] == [
        "prober",
        "transcriber",
        "analyzer",
        "previewer",
        "finalizer",
    ]

    run["execution_fence"] = 202
    run["pending_resume_payload"] = {"reviewComplete": True}
    completed = await runtime._invoke(run)

    assert completed.next == ()
    assert completed.values["review_complete"] is True
    assert "execution_fence" not in completed.values
    assert [update[3] for update in repository.updates[-2:]] == ["finalizer", "publisher"]


class PauseMonitor:
    def __init__(self, kind: str = "workflow") -> None:
        self.kind = kind

    async def request_kind(self) -> str:
        return self.kind


class PauseRepository:
    def __init__(self, kind: str = "workflow") -> None:
        self.monitor_entries = 0
        self.kind = kind

    @asynccontextmanager
    async def pause_request_monitor(
        self,
        _run_id: object,
        _execution_fence: int,
    ) -> Any:
        self.monitor_entries += 1
        yield PauseMonitor(self.kind)


@pytest.mark.asyncio
async def test_pause_request_cancels_active_invocation() -> None:
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    repository = PauseRepository()
    runtime.repository = cast(Any, repository)
    invocation_cancelled = asyncio.Event()

    async def invoke(_run: object) -> None:
        try:
            await asyncio.Future()
        finally:
            invocation_cancelled.set()

    runtime._invoke = cast(Any, invoke)

    with pytest.raises(WorkflowPauseRequested):
        await runtime._invoke_until_pause(workflow_run())

    assert invocation_cancelled.is_set()
    assert repository.monitor_entries == 1


@pytest.mark.asyncio
async def test_global_pause_cancels_active_invocation_without_pausing_the_run() -> None:
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    repository = PauseRepository("global")
    runtime.repository = cast(Any, repository)
    invocation_cancelled = asyncio.Event()

    async def invoke(_run: object) -> None:
        try:
            await asyncio.Future()
        finally:
            invocation_cancelled.set()

    runtime._invoke = cast(Any, invoke)

    with pytest.raises(WorkflowGlobalPauseRequested):
        await runtime._invoke_until_pause(workflow_run())

    assert invocation_cancelled.is_set()


class ReconciliationRepository:
    async def claim_individual_publication(self, execution_fence, connection):
        return None

    def __init__(
        self,
        *,
        running: bool = False,
        active_operation: bool = False,
        events: list[str] | None = None,
    ) -> None:
        self.running = running
        self.active_operation = active_operation
        self.events = events
        self.reconcile_calls = 0
        self.claim_fences: list[int] = []
        self.lock_connections: list[object] = []
        self.global_paused = False

    async def is_global_paused(self, lock_connection: object) -> bool:
        self.lock_connections.append(lock_connection)
        return self.global_paused

    async def has_running_runs(self, lock_connection: object) -> bool:
        self.lock_connections.append(lock_connection)
        if self.events is not None:
            self.events.append("has_running")
        return self.running

    async def has_active_operation(self, lock_connection: object) -> bool:
        self.lock_connections.append(lock_connection)
        if self.events is not None:
            self.events.append("has_operation")
        return self.active_operation

    async def reconcile_abandoned_runs(self, lock_connection: object) -> int:
        self.lock_connections.append(lock_connection)
        if self.events is not None:
            self.events.append("reconcile")
        self.reconcile_calls += 1
        return 2

    async def reconcile_abandoned_operations(self, lock_connection: object) -> int:
        self.lock_connections.append(lock_connection)
        if self.events is not None:
            self.events.append("reconcile_operation")
        recovered = int(self.active_operation)
        self.active_operation = False
        return recovered

    async def claim_operation(
        self,
        _operation_type: str,
        _execution_fence: int,
        lock_connection: object,
    ) -> None:
        self.lock_connections.append(lock_connection)
        if self.events is not None:
            self.events.append("claim_operation")
        self.active_operation = True

    async def clear_operation(
        self,
        _execution_fence: int,
        lock_connection: object,
    ) -> None:
        self.lock_connections.append(lock_connection)
        if self.events is not None:
            self.events.append("clear_operation")
        self.active_operation = False

    async def claim_next_runnable(
        self,
        execution_fence: int,
        lock_connection: object,
    ) -> None:
        self.lock_connections.append(lock_connection)
        if self.events is not None:
            self.events.append("claim")
        self.claim_fences.append(execution_fence)
        return None


class AcquiredLock:
    held = False

    def __init__(self, events: list[str] | None = None) -> None:
        self.events = events
        self.connection = object()
        self.acquisitions = 0
        self.handoff_calls = 0
        self.ensure_calls = 0

    @asynccontextmanager
    async def acquire(self) -> Any:
        self.acquisitions += 1
        self.held = True
        try:
            yield self.acquisitions
        finally:
            self.held = False

    async def wait_for_previous_owner(self) -> None:
        if self.events is not None:
            self.events.append("wait_for_previous_owner")
        self.handoff_calls += 1

    async def ensure_held(self) -> None:
        if self.events is not None:
            self.events.append("ensure_held")
        self.ensure_calls += 1

    async def run_guarded(self, operation: Any) -> Any:
        return await operation


class LockLossRepository(ReconciliationRepository):
    def __init__(self, run: dict[str, Any]) -> None:
        super().__init__()
        self.run = run
        self.retryable_calls = 0
        self.failed_calls = 0

    async def claim_next_runnable(
        self,
        execution_fence: int,
        lock_connection: object,
    ) -> dict[str, Any]:
        self.lock_connections.append(lock_connection)
        self.claim_fences.append(execution_fence)
        return self.run

    async def mark_retryable(self, *_args: object, **_kwargs: object) -> None:
        self.retryable_calls += 1

    async def mark_failed(self, *_args: object, **_kwargs: object) -> None:
        self.failed_calls += 1


class UserActionRepository(LockLossRepository):
    def __init__(self, run: dict[str, Any]) -> None:
        super().__init__(run)
        self.user_action_kwargs: dict[str, object] | None = None

    async def mark_user_action_required(self, *_args: object, **kwargs: object) -> None:
        self.user_action_kwargs = kwargs


class DeferredRepository(LockLossRepository):
    def __init__(self, run: dict[str, Any]) -> None:
        super().__init__(run)
        self.deferred_kwargs: dict[str, object] | None = None

    async def mark_deferred(self, *_args: object, **kwargs: object) -> None:
        self.deferred_kwargs = kwargs


class LostDuringWorkLock(AcquiredLock):
    async def run_guarded(self, operation: Any) -> None:
        operation.close()
        raise AdvisoryLockConnectionLost("connection dropped")


@pytest.mark.asyncio
async def test_abandoned_runs_are_reconciled_after_every_lock_acquisition() -> None:
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    repository = ReconciliationRepository()
    lock = AcquiredLock()
    runtime.repository = cast(Any, repository)
    runtime.lock = cast(Any, lock)
    runtime.checkpoints = cast(Any, FakeCheckpointManager())

    async def no_wait() -> None:
        return None

    runtime._wait_for_next_poll = no_wait

    await runtime._run_one_if_available()
    await runtime._run_one_if_available()

    assert repository.reconcile_calls == 2
    assert repository.claim_fences == [1, 2]
    assert lock.ensure_calls == 2
    assert all(connection is lock.connection for connection in repository.lock_connections)


@pytest.mark.asyncio
async def test_checkpoint_failure_does_not_claim_a_runnable_workflow() -> None:
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    repository = ReconciliationRepository()
    lock = AcquiredLock()
    checkpoints = FakeCheckpointManager(error=RuntimeError("checkpoint unavailable"))
    runtime.repository = cast(Any, repository)
    runtime.lock = cast(Any, lock)
    runtime.checkpoints = cast(Any, checkpoints)

    processed = await runtime._run_one_if_available()

    assert processed is False
    assert checkpoints.connect_calls == 1
    assert repository.claim_fences == []
    assert runtime.database_ready is False
    assert runtime._checkpointer is None


@pytest.mark.asyncio
async def test_global_pause_prevents_new_workflow_claims() -> None:
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    repository = ReconciliationRepository()
    repository.global_paused = True
    lock = AcquiredLock()
    runtime.repository = cast(Any, repository)
    runtime.lock = cast(Any, lock)
    runtime.checkpoints = cast(Any, FakeCheckpointManager())

    processed = await runtime._run_one_if_available()

    assert processed is False
    assert repository.claim_fences == []
    assert runtime.global_paused is True


@pytest.mark.asyncio
async def test_idle_executor_releases_lock_before_polling() -> None:
    runtime = WorkflowRuntime(Settings())
    repository = ReconciliationRepository()
    lock = AcquiredLock()
    runtime.repository = cast(Any, repository)
    runtime.lock = cast(Any, lock)
    runtime.checkpoints = cast(Any, FakeCheckpointManager())
    runtime.database_ready = True
    lock_states_during_poll: list[bool] = []

    async def stop_after_poll() -> None:
        lock_states_during_poll.append(lock.held)
        runtime._stop_event.set()

    runtime._wait_for_next_poll = stop_after_poll

    await runtime._run_loop()

    assert lock_states_during_poll == [False]
    assert lock.acquisitions == 1


@pytest.mark.asyncio
async def test_running_workflow_waits_for_prior_owner_before_reconciliation() -> None:
    events: list[str] = []
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    repository = ReconciliationRepository(running=True, events=events)
    lock = AcquiredLock(events)
    runtime.repository = cast(Any, repository)
    runtime.lock = cast(Any, lock)
    runtime.checkpoints = cast(Any, FakeCheckpointManager())

    async def no_wait() -> None:
        return None

    runtime._wait_for_next_poll = no_wait

    await runtime._run_one_if_available()

    assert events == [
        "has_running",
        "wait_for_previous_owner",
        "reconcile",
        "reconcile_operation",
        "claim",
    ]
    assert lock.handoff_calls == 1


@pytest.mark.asyncio
async def test_abandoned_scan_claim_enforces_handoff_before_workflow_claim() -> None:
    events: list[str] = []
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    repository = ReconciliationRepository(active_operation=True, events=events)
    lock = AcquiredLock(events)
    runtime.repository = cast(Any, repository)
    runtime.lock = cast(Any, lock)
    runtime.checkpoints = cast(Any, FakeCheckpointManager())

    await runtime._run_one_if_available()

    assert events == [
        "has_running",
        "has_operation",
        "wait_for_previous_owner",
        "reconcile",
        "reconcile_operation",
        "claim",
    ]
    assert lock.handoff_calls == 1


class ScanResult:
    pass


class Scanner:
    def __init__(self) -> None:
        self.calls = 0

    async def scan(self) -> ScanResult:
        self.calls += 1
        return ScanResult()


class AnalyticsSynchronizer:
    def __init__(self) -> None:
        self.calls = 0

    async def sync(self) -> dict[str, Any]:
        self.calls += 1
        return {
            "publishedClips": 2,
            "synchronizedClips": 2,
            "retrievedAt": "2026-08-31T00:00:00Z",
        }


class UnavailableLock:
    @asynccontextmanager
    async def acquire(self) -> Any:
        raise OperationalError("database unavailable")
        yield


@pytest.mark.asyncio
async def test_scan_maps_lock_database_failures_to_service_unavailable() -> None:
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    runtime.lock = cast(Any, UnavailableLock())

    with pytest.raises(RepositoryUnavailableError, match="PostgreSQL is unavailable"):
        await runtime.scan_sources()


@pytest.mark.asyncio
async def test_scan_honors_handoff_barrier_before_discovery() -> None:
    events: list[str] = []
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    repository = ReconciliationRepository(running=True, events=events)
    lock = AcquiredLock(events)
    scanner = Scanner()
    runtime.repository = cast(Any, repository)
    runtime.lock = cast(Any, lock)
    runtime.scanner = cast(Any, scanner)

    result = await runtime.scan_sources()

    assert isinstance(result, ScanResult)
    assert events == [
        "has_running",
        "wait_for_previous_owner",
        "reconcile",
        "reconcile_operation",
        "claim_operation",
        "ensure_held",
        "clear_operation",
    ]
    assert scanner.calls == 1


@pytest.mark.asyncio
async def test_scan_lock_loss_leaves_durable_claim_for_replacement_owner() -> None:
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    repository = ReconciliationRepository()
    lock = LostDuringWorkLock()
    scanner = Scanner()
    runtime.repository = cast(Any, repository)
    runtime.lock = cast(Any, lock)
    runtime.scanner = cast(Any, scanner)

    with pytest.raises(AdvisoryLockConnectionLost):
        await runtime.scan_sources()

    assert repository.active_operation is True


@pytest.mark.asyncio
async def test_analytics_sync_honors_handoff_and_global_operation_fence() -> None:
    events: list[str] = []
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    repository = ReconciliationRepository(active_operation=True, events=events)
    lock = AcquiredLock(events)
    analytics = AnalyticsSynchronizer()
    runtime.repository = cast(Any, repository)
    runtime.lock = cast(Any, lock)
    runtime.analytics = cast(Any, analytics)

    result = await runtime.sync_analytics()

    assert result["synchronizedClips"] == 2
    assert analytics.calls == 1
    assert events == [
        "has_running",
        "has_operation",
        "wait_for_previous_owner",
        "reconcile",
        "reconcile_operation",
        "claim_operation",
        "ensure_held",
        "clear_operation",
    ]
    assert repository.active_operation is False


@pytest.mark.asyncio
async def test_analytics_lock_loss_leaves_durable_claim_for_replacement_owner() -> None:
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    repository = ReconciliationRepository()
    lock = LostDuringWorkLock()
    analytics = AnalyticsSynchronizer()
    runtime.repository = cast(Any, repository)
    runtime.lock = cast(Any, lock)
    runtime.analytics = cast(Any, analytics)

    with pytest.raises(AdvisoryLockConnectionLost):
        await runtime.sync_analytics()

    assert repository.active_operation is True


@pytest.mark.asyncio
async def test_lock_loss_leaves_running_row_for_next_owner() -> None:
    run = workflow_run()
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    repository = LockLossRepository(run)
    lock = LostDuringWorkLock()
    runtime.repository = cast(Any, repository)
    runtime.lock = cast(Any, lock)
    runtime.checkpoints = cast(Any, FakeCheckpointManager())

    await runtime._run_one_if_available()

    assert repository.retryable_calls == 0
    assert repository.reconcile_calls == 1
    assert runtime.active_run_id is None


@pytest.mark.asyncio
async def test_permanent_source_validation_failure_is_terminal() -> None:
    run = workflow_run()
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    repository = LockLossRepository(run)
    runtime.repository = cast(Any, repository)
    runtime.lock = cast(Any, AcquiredLock())
    runtime.checkpoints = cast(Any, FakeCheckpointManager())

    async def invalid_source(_run: object) -> None:
        raise SourceValidationError("source contains no timeline video stream")

    async def unavailable_snapshot(_run: object) -> None:
        raise RuntimeError("no snapshot")

    runtime._invoke_until_pause = cast(Any, invalid_source)
    runtime._get_snapshot = cast(Any, unavailable_snapshot)

    processed = await runtime._run_one_if_available()

    assert processed is True
    assert repository.failed_calls == 1
    assert repository.retryable_calls == 0
    assert runtime.active_run_id is None


@pytest.mark.asyncio
async def test_retryable_user_action_preserves_an_uncheckpointed_review_resume() -> None:
    run = workflow_run()
    run["pending_resume_payload"] = {"reviewComplete": True}
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    repository = UserActionRepository(run)
    runtime.repository = cast(Any, repository)
    runtime.lock = cast(Any, AcquiredLock())
    runtime.checkpoints = cast(Any, FakeCheckpointManager())

    async def needs_operator_action(_run: object) -> None:
        raise WorkflowUserActionRequiredError("face detector is unavailable")

    async def interrupted_review(_run: object) -> FakeSnapshot:
        return FakeSnapshot(
            values={"current_node": "finalizer"},
            next_nodes=("finalizer",),
            interrupts=(SimpleNamespace(value={"kind": "review_required"}),),
        )

    runtime._invoke_until_pause = cast(Any, needs_operator_action)
    runtime._get_snapshot = cast(Any, interrupted_review)

    processed = await runtime._run_one_if_available()

    assert processed is True
    assert repository.user_action_kwargs is not None
    assert repository.user_action_kwargs["required_action"] == "retry"
    assert repository.user_action_kwargs["clear_pending_resume"] is False


@pytest.mark.asyncio
async def test_external_processing_wait_returns_run_to_the_durable_fifo() -> None:
    run = workflow_run()
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    repository = DeferredRepository(run)
    runtime.repository = cast(Any, repository)
    runtime.lock = cast(Any, AcquiredLock())
    runtime.checkpoints = cast(Any, FakeCheckpointManager())

    async def waiting_for_youtube(_run: object) -> None:
        raise WorkflowDeferredError("YouTube is processing", 30)

    async def publisher_snapshot(_run: object) -> FakeSnapshot:
        return FakeSnapshot(
            values={"current_node": "publisher"},
            next_nodes=("publisher",),
            checkpoint_id="youtube-wait",
        )

    runtime._invoke_until_pause = cast(Any, waiting_for_youtube)
    runtime._get_snapshot = cast(Any, publisher_snapshot)

    processed = await runtime._run_one_if_available()

    assert processed is True
    assert repository.deferred_kwargs is not None
    assert repository.deferred_kwargs["current_node"] == "publisher"
    assert repository.deferred_kwargs["checkpoint_id"] == "youtube-wait"
    assert repository.retryable_calls == 0


@pytest.mark.asyncio
async def test_analysis_rate_limit_returns_run_to_the_durable_fifo() -> None:
    run = workflow_run()
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    repository = DeferredRepository(run)
    runtime.repository = cast(Any, repository)
    runtime.lock = cast(Any, AcquiredLock())
    runtime.checkpoints = cast(Any, FakeCheckpointManager())

    async def rate_limited(_run: object) -> None:
        raise AnalysisRetryableError("OpenAI rate limit", 45)

    async def analyzer_snapshot(_run: object) -> FakeSnapshot:
        return FakeSnapshot(
            values={"current_node": "analyzer"},
            next_nodes=("analyzer",),
            checkpoint_id="analysis-rate-limit",
        )

    runtime._invoke_until_pause = cast(Any, rate_limited)
    runtime._get_snapshot = cast(Any, analyzer_snapshot)

    processed = await runtime._run_one_if_available()

    assert processed is True
    assert repository.deferred_kwargs is not None
    assert repository.deferred_kwargs["current_node"] == "analyzer"
    assert repository.deferred_kwargs["checkpoint_id"] == "analysis-rate-limit"
    assert repository.retryable_calls == 0


def test_snapshot_progress_records_suspended_node_and_checkpoint() -> None:
    snapshot = FakeSnapshot(
        values={"current_node": "previewer"},
        next_nodes=("finalizer",),
        checkpoint_id="checkpoint-123",
    )

    assert WorkflowRuntime._snapshot_progress(snapshot) == (
        "finalizer",
        "checkpoint-123",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "deferred", "attention", "lock_loss"])
async def test_individual_publications_are_fenced_without_claiming_source_run(monkeypatch, outcome):
    class ClipRepository(ReconciliationRepository):
        def __init__(self):
            super().__init__()
            self.finished = []

        async def claim_individual_publication(self, fence, connection):
            return {"id": uuid4(), "execution_fence": fence}

        async def finish_individual_publication_step(self, upload, **kwargs):
            self.finished.append(kwargs)

    async def process(*args):
        assert args[1]["execution_fence"] == 1
        assert repository.active_operation
        if outcome == "deferred":
            raise WorkflowDeferredError("Still processing", 30)
        if outcome == "attention":
            raise WorkflowUserActionRequiredError("Reconnect")
        if outcome == "lock_loss":
            raise AdvisoryLockConnectionLost("Disconnected")

    monkeypatch.setattr("greenlight_workflow.runtime.process_individual_publication", process)
    runtime = WorkflowRuntime(Settings(workflow_executor_enabled=False))
    repository = ClipRepository()
    runtime.repository = cast(Any, repository)
    runtime.lock = cast(Any, AcquiredLock())
    if outcome == "lock_loss":
        with pytest.raises(AdvisoryLockConnectionLost):
            await runtime._run_one_if_available()
        assert repository.active_operation
        assert repository.finished == []
    else:
        assert await runtime._run_one_if_available()
        assert not repository.active_operation
        expected = (
            {"delay": 30}
            if outcome == "deferred"
            else {"status": "user_action_required", "error": "Reconnect"}
            if outcome == "attention"
            else {}
        )
        assert repository.finished == [expected]
    assert repository.claim_fences == []
