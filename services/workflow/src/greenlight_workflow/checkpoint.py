from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection, sql
from psycopg.rows import dict_row


class CheckpointManager:
    """Own the dedicated LangGraph schema and its long-lived checkpointer connection."""

    def __init__(self, database_url: str, schema: str) -> None:
        self._database_url = database_url
        self._schema = schema
        self._connection: AsyncConnection[dict[str, Any]] | None = None
        self.saver: AsyncPostgresSaver | None = None
        self._lock = asyncio.Lock()

    async def connect(self) -> AsyncPostgresSaver:
        async with self._lock:
            if self.saver is not None and self._connection is not None:
                try:
                    await asyncio.wait_for(self._connection.execute("SELECT 1"), timeout=5)
                except Exception:
                    stale_connection = self._connection
                    self._connection = None
                    self.saver = None
                    with suppress(Exception):
                        await stale_connection.close()
                else:
                    return self.saver
            else:
                self._connection = None
                self.saver = None
            return await self._connect()

    async def _connect(self) -> AsyncPostgresSaver:
        bootstrap = await AsyncConnection.connect(
            self._database_url,
            autocommit=True,
            connect_timeout=5,
            prepare_threshold=0,
            row_factory=dict_row,
        )
        try:
            await bootstrap.execute(
                sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(self._schema))
            )
        finally:
            await bootstrap.close()

        connection = await AsyncConnection.connect(
            self._database_url,
            autocommit=True,
            connect_timeout=5,
            prepare_threshold=0,
            row_factory=dict_row,
        )
        try:
            await connection.execute(
                sql.SQL("SET search_path TO {}, public").format(sql.Identifier(self._schema))
            )
            saver = AsyncPostgresSaver(connection)
            await saver.setup()
        except BaseException:
            await connection.close()
            raise
        self._connection = connection
        self.saver = saver
        return saver

    async def close(self) -> None:
        async with self._lock:
            connection = self._connection
            self._connection = None
            self.saver = None
            if connection is not None:
                await connection.close()
