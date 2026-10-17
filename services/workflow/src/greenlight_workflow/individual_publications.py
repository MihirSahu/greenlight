"""Fenced, single-clip media work independent of a source's review checkpoint."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection

from .config import Settings
from .graph.state import WorkflowState
from .publishing import PublishingService
from .rendering import RenderingService
from .repository import InvalidWorkflowTransitionError, WorkflowRepository, WorkflowRunRecord
from .youtube import YouTubeClient


class PublicationRepository(WorkflowRepository):
    def __init__(self, settings: Settings, upload: WorkflowRunRecord) -> None:
        super().__init__(settings.database_url)
        self.upload = upload

    async def _assert_execution_fence(
        self,
        connection: AsyncConnection[dict[str, Any]],
        run_id: UUID,
        source_id: UUID,
        execution_fence: int,
    ) -> None:
        cursor = await connection.execute(
            """
            SELECT yu.id FROM youtube_uploads yu
              JOIN workflow_runs wr ON wr.id = yu.workflow_run_id
              JOIN clip_candidates cc ON cc.id = yu.clip_candidate_id
              JOIN workflow_operation_claims oc ON oc.operation_name = 'media'
             WHERE yu.id = %s AND yu.workflow_run_id = %s AND wr.source_id = %s
               AND yu.execution_fence = %s AND oc.execution_fence = %s
               AND oc.operation_type = 'individual_publication'
               AND wr.current_node IS DISTINCT FROM 'clips_deleted'
               AND cc.review_status = 'approved' AND cc.publication_authorized_at IS NOT NULL
               AND cc.workflow_run_id = wr.id AND cc.source_id = wr.source_id
               AND cc.approved_preview_artifact_id IS NOT NULL
               AND cc.approved_preview_checksum IS NOT NULL
             FOR UPDATE OF yu, oc
            """,
            (self.upload["id"], run_id, source_id, execution_fence, execution_fence),
        )
        if await cursor.fetchone() is None:
            raise InvalidWorkflowTransitionError("The individual publication lease was lost")

    async def count_render_candidates(
        self,
        run_id: UUID,
        source_id: UUID,
        execution_fence: int,
        *,
        approved_only: bool,
    ) -> int:
        if not approved_only:
            raise InvalidWorkflowTransitionError(
                "An individual publication can only render its approved clip"
            )
        async with self._connection() as connection:
            await self._assert_execution_fence(connection, run_id, source_id, execution_fence)
        return 1

    async def get_render_candidate(
        self,
        run_id: UUID,
        source_id: UUID,
        execution_fence: int,
        ordinal: int,
        *,
        approved_only: bool,
    ) -> WorkflowRunRecord | None:
        await self.count_render_candidates(
            run_id, source_id, execution_fence, approved_only=approved_only
        )
        if ordinal != 0:
            return None
        return await self.get_sample_candidate(source_id, self.upload["clip_candidate_id"])

    async def persist_processing_artifact(self, **values: Any) -> UUID:
        if values.get("clip_candidate_id") != self.upload["clip_candidate_id"]:
            raise InvalidWorkflowTransitionError("Artifact does not belong to this publication")
        return await super().persist_processing_artifact(**values)

    async def get_publication_queue(
        self,
        run_id: UUID,
        source_id: UUID,
        execution_fence: int,
    ) -> list[WorkflowRunRecord]:
        return [
            row
            for row in await super().get_publication_queue(run_id, source_id, execution_fence)
            if row["id"] == self.upload["id"]
        ]


async def process_individual_publication(
    settings: Settings,
    upload: WorkflowRunRecord,
    youtube: YouTubeClient,
    paused: Callable[[], Awaitable[bool]],
    rendering: RenderingService | None = None,
) -> None:
    repository = PublicationRepository(settings, upload)
    fence = int(upload["execution_fence"])
    state: WorkflowState = {
        "workflow_run_id": str(upload["workflow_run_id"]),
        "source_id": str(upload["source_id"]),
        "approved_clip_cursor": 0,
    }

    async def step() -> None:
        if upload["final_artifact_id"] is None:
            renderer = (
                rendering.for_repository(repository)
                if rendering
                else RenderingService(settings, repository)
            )
            await renderer.render_final(state, fence)
        else:
            await PublishingService(settings, repository, youtube).publish_next(state, fence)

    async def watch_pause() -> None:
        interval = asyncio.Event()
        while not await paused():
            try:
                await asyncio.wait_for(interval.wait(), timeout=0.25)
            except TimeoutError:
                pass

    task, monitor = asyncio.create_task(step()), asyncio.create_task(watch_pause())
    try:
        done, _ = await asyncio.wait({task, monitor}, return_when=asyncio.FIRST_COMPLETED)
        if monitor in done:
            await monitor
        else:
            await task
    finally:
        task.cancel()
        monitor.cancel()
        await asyncio.gather(task, monitor, return_exceptions=True)
