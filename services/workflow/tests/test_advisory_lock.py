from __future__ import annotations

import asyncio
from typing import Any, cast

import pytest

import greenlight_workflow.advisory_lock as advisory_lock_module
from greenlight_workflow.advisory_lock import (
    AdvisoryLockConnectionLost,
    ExecutorAdvisoryLock,
    terminate_service_process,
)


class HealthyConnection:
    def __init__(self) -> None:
        self.probes = 0

    async def execute(self, _query: object) -> None:
        self.probes += 1


class FenceCursor:
    async def fetchone(self) -> dict[str, object]:
        return {"acquired": True, "fence_token": 4242}


class FenceConnection:
    closed = False

    def __init__(self) -> None:
        self.queries: list[object] = []
        self.closed_by_client = False

    async def execute(self, query: object, _parameters: object = None) -> FenceCursor:
        self.queries.append(query)
        return FenceCursor()

    async def close(self) -> None:
        self.closed_by_client = True


class FakeAsyncConnection:
    connection = FenceConnection()

    @classmethod
    async def connect(cls, *_args: object, **_kwargs: object) -> FenceConnection:
        cls.connection = FenceConnection()
        return cls.connection


@pytest.mark.asyncio
async def test_acquisition_assigns_a_postgresql_fence_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(advisory_lock_module, "AsyncConnection", FakeAsyncConnection)
    lock = ExecutorAdvisoryLock("postgresql://unused", 1)

    async with lock.acquire() as fence_token:
        assert fence_token == 4242
        assert lock.fence_token == 4242

    assert lock.fence_token is None
    assert FakeAsyncConnection.connection.closed_by_client


@pytest.mark.asyncio
async def test_same_process_contention_fails_fast(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(advisory_lock_module, "AsyncConnection", FakeAsyncConnection)
    lock = ExecutorAdvisoryLock("postgresql://unused", 1)

    async with lock.acquire() as first_fence:
        assert first_fence == 4242
        async with asyncio.timeout(0.1):
            async with lock.acquire() as competing_fence:
                assert competing_fence is None

    assert not lock._local_guard.locked()


@pytest.mark.asyncio
async def test_guard_cancellation_stops_child_operation() -> None:
    lock = ExecutorAdvisoryLock("postgresql://unused", 1)
    lock.held = True
    lock.fence_token = 1
    lock._connection = cast(Any, HealthyConnection())
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def operation() -> None:
        started.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    guard = asyncio.create_task(lock.run_guarded(operation()))
    await started.wait()
    guard.cancel()

    with pytest.raises(asyncio.CancelledError):
        await guard

    assert cancelled.is_set()


class FailedConnection:
    async def execute(self, _query: object) -> None:
        raise ConnectionError("connection dropped")


@pytest.mark.asyncio
async def test_lock_loss_cancels_child_before_guard_returns() -> None:
    lock = ExecutorAdvisoryLock(
        "postgresql://unused",
        1,
        probe_interval_seconds=0.01,
        probe_timeout_seconds=0.1,
    )
    lock.held = True
    lock.fence_token = 1
    lock._connection = cast(Any, FailedConnection())
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def operation() -> None:
        started.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    with pytest.raises(AdvisoryLockConnectionLost):
        await lock.run_guarded(operation())

    assert started.is_set()
    assert cancelled.is_set()


@pytest.mark.asyncio
async def test_completed_operation_reprobes_lock_before_returning() -> None:
    lock = ExecutorAdvisoryLock(
        "postgresql://unused",
        1,
        probe_interval_seconds=0.1,
        probe_timeout_seconds=0.01,
    )
    lock.held = True
    lock.fence_token = 1
    lock._connection = cast(Any, FailedConnection())

    async def operation() -> str:
        return "completed"

    with pytest.raises(AdvisoryLockConnectionLost):
        await lock.run_guarded(operation())


class FailClosed(BaseException):
    pass


@pytest.mark.asyncio
async def test_stubborn_operation_triggers_fail_closed_at_grace_deadline() -> None:
    fail_closed = asyncio.Event()

    def stop_service(_reason: str) -> None:
        fail_closed.set()
        raise FailClosed

    lock = ExecutorAdvisoryLock(
        "postgresql://unused",
        1,
        probe_interval_seconds=0.01,
        probe_timeout_seconds=0.01,
        cancellation_grace_seconds=0.02,
        handoff_grace_seconds=0.04,
        fail_closed=cast(Any, stop_service),
    )
    lock.held = True
    lock.fence_token = 1
    lock._connection = cast(Any, HealthyConnection())
    started = asyncio.Event()

    async def operation() -> None:
        started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            await fail_closed.wait()

    guard = asyncio.create_task(lock.run_guarded(operation()))
    await started.wait()
    started_at = asyncio.get_running_loop().time()
    guard.cancel()

    with pytest.raises(FailClosed):
        await guard

    elapsed = asyncio.get_running_loop().time() - started_at
    assert elapsed >= 0.01
    assert elapsed < 0.2


def test_production_fail_closed_handler_hard_exits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exit_codes: list[int] = []

    def fake_exit(code: int) -> None:
        exit_codes.append(code)
        raise FailClosed

    monkeypatch.setattr(advisory_lock_module.os, "_exit", fake_exit)

    with pytest.raises(FailClosed):
        terminate_service_process("unsafe handoff")

    assert exit_codes == [70]


@pytest.mark.asyncio
async def test_handoff_barrier_probes_new_owner_connection() -> None:
    connection = HealthyConnection()
    lock = ExecutorAdvisoryLock(
        "postgresql://unused",
        1,
        probe_interval_seconds=0.01,
        probe_timeout_seconds=0.01,
        cancellation_grace_seconds=0.01,
        handoff_grace_seconds=0.04,
    )
    lock.held = True
    lock.fence_token = 42
    lock._connection = cast(Any, connection)

    await lock.wait_for_previous_owner()

    assert connection.probes >= 2
