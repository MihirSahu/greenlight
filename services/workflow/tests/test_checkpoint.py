from __future__ import annotations

from typing import Any, cast

import pytest

import greenlight_workflow.checkpoint as checkpoint_module
from greenlight_workflow.checkpoint import CheckpointManager


class FakeConnection:
    def __init__(self) -> None:
        self.closed = False

    async def execute(self, _query: object) -> None:
        return None

    async def close(self) -> None:
        self.closed = True


class FakeAsyncConnection:
    connections: list[FakeConnection] = []

    @classmethod
    async def connect(cls, *_args: object, **_kwargs: object) -> FakeConnection:
        connection = FakeConnection()
        cls.connections.append(connection)
        return connection


class FailingSaver:
    def __init__(self, _connection: object) -> None:
        pass

    async def setup(self) -> None:
        raise RuntimeError("checkpoint DDL failed")


@pytest.mark.asyncio
async def test_setup_failure_closes_bootstrap_and_checkpoint_connections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakeAsyncConnection.connections = []
    monkeypatch.setattr(checkpoint_module, "AsyncConnection", FakeAsyncConnection)
    monkeypatch.setattr(checkpoint_module, "AsyncPostgresSaver", FailingSaver)
    manager = CheckpointManager("postgresql://unused", "langgraph")

    with pytest.raises(RuntimeError, match="checkpoint DDL failed"):
        await manager.connect()

    assert len(FakeAsyncConnection.connections) == 2
    assert all(connection.closed for connection in FakeAsyncConnection.connections)
    assert manager.saver is None


class CloseFailureConnection(FakeConnection):
    async def close(self) -> None:
        raise RuntimeError("close failed")


@pytest.mark.asyncio
async def test_close_clears_cached_objects_when_connection_close_fails() -> None:
    manager = CheckpointManager("postgresql://unused", "langgraph")
    manager._connection = cast(Any, CloseFailureConnection())
    manager.saver = cast(Any, FailingSaver(object()))

    with pytest.raises(RuntimeError, match="close failed"):
        await manager.close()

    assert manager._connection is None
    assert manager.saver is None


class StaleConnection(FakeConnection):
    async def execute(self, _query: object) -> None:
        raise RuntimeError("connection lost")


@pytest.mark.asyncio
async def test_connect_replaces_a_stale_cached_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stale = StaleConnection()
    manager = CheckpointManager("postgresql://unused", "langgraph")
    manager._connection = cast(Any, stale)
    manager.saver = cast(Any, FailingSaver(object()))
    FakeAsyncConnection.connections = []
    monkeypatch.setattr(checkpoint_module, "AsyncConnection", FakeAsyncConnection)

    class WorkingSaver:
        def __init__(self, _connection: object) -> None:
            pass

        async def setup(self) -> None:
            return None

    monkeypatch.setattr(checkpoint_module, "AsyncPostgresSaver", WorkingSaver)

    replacement = await manager.connect()

    assert isinstance(replacement, WorkingSaver)
    assert stale.closed
    assert len(FakeAsyncConnection.connections) == 2
