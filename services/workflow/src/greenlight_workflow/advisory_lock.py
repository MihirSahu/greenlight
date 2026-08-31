from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager, suppress
from typing import Any, NoReturn, TypeVar

from psycopg import AsyncConnection
from psycopg.rows import dict_row

T = TypeVar("T")


class AdvisoryLockConnectionLost(RuntimeError):
    pass


FailClosedHandler = Callable[[str], NoReturn]


def terminate_service_process(_reason: str) -> NoReturn:
    """Exit immediately rather than permit an unsafe executor handoff."""

    os._exit(70)


class ExecutorAdvisoryLock:
    """A fenced session lock held for one continuous graph run.

    A new owner waits through the prior owner's bounded lock-loss detection window
    before it reconciles a still-running workflow. The monotonically increasing
    PostgreSQL transaction ID fences stale owners from committing domain state.
    """

    def __init__(
        self,
        database_url: str,
        key: int,
        *,
        probe_interval_seconds: float = 0.25,
        probe_timeout_seconds: float = 1.0,
        cancellation_grace_seconds: float = 0.5,
        handoff_grace_seconds: float = 2.0,
        fail_closed: FailClosedHandler = terminate_service_process,
    ) -> None:
        if (
            min(
                probe_interval_seconds,
                probe_timeout_seconds,
                cancellation_grace_seconds,
            )
            <= 0
        ):
            raise ValueError("Advisory-lock timing values must be positive")
        minimum_handoff = (
            probe_interval_seconds + probe_timeout_seconds + cancellation_grace_seconds
        )
        if handoff_grace_seconds < minimum_handoff:
            raise ValueError("The handoff grace must cover lock-loss detection and cancellation")
        self._database_url = database_url
        self._key = key
        self._probe_interval_seconds = probe_interval_seconds
        self._probe_timeout_seconds = probe_timeout_seconds
        self._cancellation_grace_seconds = cancellation_grace_seconds
        self._handoff_grace_seconds = handoff_grace_seconds
        self._fail_closed = fail_closed
        self._local_guard = asyncio.Lock()
        self._connection: AsyncConnection[dict[str, Any]] | None = None
        self.held = False
        self.fence_token: int | None = None

    @property
    def connection(self) -> AsyncConnection[dict[str, Any]]:
        self._require_ownership()
        assert self._connection is not None
        return self._connection

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[int | None]:
        if self._local_guard.locked():
            yield None
            return
        await self._local_guard.acquire()
        try:
            connection = await AsyncConnection.connect(
                self._database_url,
                autocommit=True,
                connect_timeout=5,
                prepare_threshold=0,
                row_factory=dict_row,
            )
            self._connection = connection
            try:
                cursor = await connection.execute(
                    """
                    WITH lock_attempt AS MATERIALIZED (
                        SELECT pg_try_advisory_lock(%s) AS acquired
                    )
                    SELECT acquired,
                           CASE WHEN acquired THEN txid_current()::bigint END AS fence_token
                      FROM lock_attempt
                    """,
                    (self._key,),
                )
                row = await cursor.fetchone()
                acquired = bool(row and row["acquired"])
                self.held = acquired
                self.fence_token = int(row["fence_token"]) if acquired and row else None
                yield self.fence_token
            finally:
                if self.held and not connection.closed:
                    try:
                        await asyncio.wait_for(
                            connection.execute(
                                "SELECT pg_advisory_unlock(%s)",
                                (self._key,),
                            ),
                            timeout=self._probe_timeout_seconds,
                        )
                    except Exception:
                        pass
                self.held = False
                self.fence_token = None
                self._connection = None
                with suppress(Exception):
                    await asyncio.wait_for(
                        connection.close(),
                        timeout=self._probe_timeout_seconds,
                    )
        finally:
            self._local_guard.release()

    async def wait_for_previous_owner(self) -> None:
        """Hold the new lock through the prior owner's cancellation window."""

        self._require_ownership()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._handoff_grace_seconds
        while True:
            await self._probe_connection()
            remaining = deadline - loop.time()
            if remaining <= 0:
                return
            await asyncio.sleep(min(self._probe_interval_seconds, remaining))

    async def ensure_held(self) -> None:
        self._require_ownership()
        await self._probe_connection()

    async def run_guarded(self, operation: Coroutine[Any, Any, T]) -> T:
        try:
            self._require_ownership()
        except RuntimeError:
            operation.close()
            raise

        operation_task: asyncio.Task[T] = asyncio.create_task(operation)
        monitor_task = asyncio.create_task(self._monitor_connection())
        try:
            done, _ = await asyncio.wait(
                {operation_task, monitor_task},
                return_when=asyncio.FIRST_COMPLETED,
            )

            if monitor_task in done:
                error = monitor_task.exception()
                if error is not None:
                    raise AdvisoryLockConnectionLost(
                        "The advisory-lock connection was lost during graph execution"
                    ) from error
                raise AdvisoryLockConnectionLost(
                    "The advisory-lock monitor stopped during graph execution"
                )

            await self.ensure_held()
            return await operation_task
        finally:
            for task in (operation_task, monitor_task):
                if not task.done():
                    task.cancel()
            done, pending = await asyncio.wait(
                {operation_task, monitor_task},
                timeout=self._cancellation_grace_seconds,
            )
            if pending:
                self._fail_closed("The active operation did not stop inside the fencing window")
            await asyncio.gather(*done, return_exceptions=True)

    async def _monitor_connection(self) -> None:
        self._require_ownership()
        while True:
            await asyncio.sleep(self._probe_interval_seconds)
            await self._probe_connection()

    async def _probe_connection(self) -> None:
        connection = self._connection
        if connection is None:
            raise AdvisoryLockConnectionLost("The advisory-lock connection is unavailable")
        try:
            await asyncio.wait_for(
                connection.execute("SELECT 1"),
                timeout=self._probe_timeout_seconds,
            )
        except Exception as error:
            raise AdvisoryLockConnectionLost("The advisory-lock connection was lost") from error

    def _require_ownership(self) -> None:
        if not self.held or self._connection is None or self.fence_token is None:
            raise RuntimeError("The executor advisory lock is not held")
