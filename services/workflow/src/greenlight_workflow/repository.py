from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid4

from psycopg import AsyncConnection, sql
from psycopg import Error as PsycopgError
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

WorkflowRunRecord = Mapping[str, Any]


class RepositoryUnavailableError(RuntimeError):
    pass


class WorkflowNotFoundError(RuntimeError):
    pass


class InvalidWorkflowTransitionError(RuntimeError):
    pass


class GlobalPauseActiveError(InvalidWorkflowTransitionError):
    pass


class SourceNotFoundError(RuntimeError):
    pass


class ConfigurationSnapshotNotFoundError(RuntimeError):
    pass


class PauseRequestMonitor:
    """Poll one running workflow over a dedicated autocommit connection."""

    def __init__(
        self,
        connection: AsyncConnection[dict[str, Any]],
        run_id: UUID,
        execution_fence: int,
    ) -> None:
        self._connection = connection
        self._run_id = run_id
        self._execution_fence = execution_fence

    async def request_kind(self) -> str | None:
        cursor = await self._connection.execute(
            """
            SELECT wr.pause_requested_at IS NOT NULL AS workflow_requested,
                   COALESCE(wc.processing_paused, false) AS global_requested
              FROM workflow_runs wr
              LEFT JOIN workflow_controls wc ON wc.id = 'global'
             WHERE wr.id = %s AND wr.status = 'running' AND wr.execution_fence = %s
            """,
            (self._run_id, self._execution_fence),
        )
        row = await cursor.fetchone()
        if not row:
            return None
        if row["workflow_requested"]:
            return "workflow"
        if row["global_requested"]:
            return "global"
        return None

    async def is_requested(self) -> bool:
        return await self.request_kind() is not None


class WorkflowRepository:
    """Python-owned processing-state persistence.

    Domain DDL remains entirely under Drizzle. This repository only performs DML
    against the migrated schema.
    """

    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    @asynccontextmanager
    async def _connection(self) -> AsyncIterator[AsyncConnection[dict[str, Any]]]:
        try:
            connection = await AsyncConnection.connect(
                self._database_url,
                connect_timeout=5,
                row_factory=dict_row,
                prepare_threshold=0,
            )
        except Exception as error:
            raise RepositoryUnavailableError("PostgreSQL is unavailable") from error
        try:
            yield connection
        except PsycopgError as error:
            raise RepositoryUnavailableError("PostgreSQL operation failed") from error
        finally:
            with suppress(Exception):
                await connection.close()

    @asynccontextmanager
    async def pause_request_monitor(
        self,
        run_id: UUID,
        execution_fence: int,
    ) -> AsyncIterator[PauseRequestMonitor]:
        """Reuse one connection while an active operation checks for pause."""

        try:
            connection = await AsyncConnection.connect(
                self._database_url,
                autocommit=True,
                connect_timeout=5,
                row_factory=dict_row,
                prepare_threshold=0,
            )
        except Exception as error:
            raise RepositoryUnavailableError("PostgreSQL is unavailable") from error
        try:
            yield PauseRequestMonitor(connection, run_id, execution_fence)
        except PsycopgError as error:
            raise RepositoryUnavailableError("PostgreSQL operation failed") from error
        finally:
            with suppress(Exception):
                await connection.close()

    async def ping(self) -> bool:
        try:
            async with self._connection() as connection:
                cursor = await connection.execute(
                    """
                    SELECT to_regclass('public.sources') IS NOT NULL
                       AND to_regclass('public.workflow_runs') IS NOT NULL
                       AND to_regclass('public.transcripts') IS NOT NULL
                       AND to_regclass('public.clip_candidates') IS NOT NULL
                       AND to_regclass('public.artifacts') IS NOT NULL
                       AND to_regclass('public.workflow_events') IS NOT NULL
                       AND to_regclass('public.workflow_operation_claims') IS NOT NULL
                       AND to_regclass('public.workflow_controls') IS NOT NULL
                       AND to_regclass('public.youtube_uploads') IS NOT NULL
                       AND to_regclass('public.youtube_oauth_credentials') IS NOT NULL
                       AND to_regclass('public.analytics_snapshots') IS NOT NULL
                       AND to_regclass('public.configuration_snapshots') IS NOT NULL
                       AND to_regclass('public.settings') IS NOT NULL
                       AND EXISTS (
                           SELECT 1
                             FROM information_schema.columns
                            WHERE table_schema = 'public'
                              AND table_name = 'workflow_runs'
                              AND column_name = 'execution_fence'
                       )
                       AND EXISTS (
                           SELECT 1
                             FROM information_schema.columns
                            WHERE table_schema = 'public'
                              AND table_name = 'workflow_runs'
                              AND column_name = 'pending_resume_payload'
                       )
                       AND EXISTS (
                           SELECT 1
                             FROM information_schema.columns
                            WHERE table_schema = 'public'
                              AND table_name = 'workflow_runs'
                              AND column_name = 'effective_configuration'
                       )
                       AND EXISTS (
                           SELECT 1
                             FROM information_schema.columns
                            WHERE table_schema = 'public'
                              AND table_name = 'workflow_runs'
                              AND column_name = 'required_action'
                       )
                       AND EXISTS (
                           SELECT 1 FROM information_schema.columns
                            WHERE table_schema = 'public' AND table_name = 'youtube_uploads'
                              AND column_name = 'availability_check_token'
                       )
                       AND EXISTS (
                           SELECT 1 FROM information_schema.columns
                            WHERE table_schema = 'public' AND table_name = 'sources'
                              AND column_name = 'file_available'
                       )
                       AND EXISTS (
                           SELECT 1 FROM information_schema.columns
                            WHERE table_schema = 'public' AND table_name = 'youtube_uploads'
                              AND column_name = 'execution_fence'
                       ) AS healthy
                    """
                )
                row = await cursor.fetchone()
                return bool(row and row["healthy"])
        except RepositoryUnavailableError:
            return False

    async def get_workflow_control(self) -> WorkflowRunRecord:
        async with self._connection() as connection:
            await connection.execute(
                """
                INSERT INTO workflow_controls (id)
                VALUES ('global')
                ON CONFLICT (id) DO NOTHING
                """
            )
            cursor = await connection.execute(
                """
                SELECT processing_paused, paused_at, updated_at
                  FROM workflow_controls
                 WHERE id = 'global'
                """
            )
            row = await cursor.fetchone()
            await connection.commit()
            assert row is not None
            return row

    async def is_global_paused(
        self,
        connection: AsyncConnection[dict[str, Any]] | None = None,
    ) -> bool:
        if connection is None:
            async with self._connection() as owned_connection:
                return await self.is_global_paused(owned_connection)
        cursor = await connection.execute(
            """
            SELECT COALESCE(
                (SELECT processing_paused FROM workflow_controls WHERE id = 'global'),
                false
            ) AS processing_paused
            """
        )
        row = await cursor.fetchone()
        return bool(row and row["processing_paused"])

    async def set_global_pause(self, paused: bool) -> WorkflowRunRecord:
        async with self._connection() as connection:
            cursor = await connection.execute(
                """
                INSERT INTO workflow_controls (
                    id, processing_paused, paused_at, updated_at
                )
                VALUES (
                    'global', %s,
                    CASE WHEN %s THEN now() ELSE NULL END,
                    now()
                )
                ON CONFLICT (id) DO UPDATE
                    SET processing_paused = EXCLUDED.processing_paused,
                        paused_at = EXCLUDED.paused_at,
                        updated_at = now()
                RETURNING processing_paused, paused_at, updated_at
                """,
                (paused, paused),
            )
            row = await cursor.fetchone()
            await connection.commit()
            assert row is not None
            return row

    async def list_runs(
        self,
        limit: int = 50,
        offset: int = 0,
    ) -> list[WorkflowRunRecord]:
        async with self._connection() as connection:
            cursor = await connection.execute(
                """
                SELECT id, source_id, thread_id, graph_version, config_revision,
                       status::text AS status, current_node, attempt_count,
                       requested_at, ready_at, started_at, finished_at, error,
                       required_action
                  FROM workflow_runs
                 ORDER BY requested_at DESC, id DESC
                 LIMIT %s OFFSET %s
                """,
                (limit, offset),
            )
            return list(await cursor.fetchall())

    async def count_runs(self) -> int:
        async with self._connection() as connection:
            cursor = await connection.execute(
                "SELECT COUNT(*)::integer AS count FROM workflow_runs"
            )
            row = await cursor.fetchone()
            return int(row["count"]) if row else 0

    async def list_open_runs(self) -> list[WorkflowRunRecord]:
        async with self._connection() as connection:
            cursor = await connection.execute(
                """
                SELECT id, source_id, thread_id, graph_version, config_revision,
                       status::text AS status, current_node, attempt_count,
                       requested_at, ready_at, started_at, finished_at, error,
                       required_action
                  FROM workflow_runs
                 WHERE status NOT IN ('completed', 'failed')
                 ORDER BY requested_at DESC, id DESC
                """
            )
            return list(await cursor.fetchall())

    async def list_sources(
        self,
        limit: int = 200,
        offset: int = 0,
        source_status: str | None = None,
    ) -> list[WorkflowRunRecord]:
        async with self._connection() as connection:
            cursor = await connection.execute(
                """
                SELECT s.id, s.content_hash, s.original_path, s.file_size_bytes,
                       s.modified_at, s.technical_metadata, s.status::text AS status,
                       s.ownership_acknowledged_at, s.created_at, s.updated_at,
                       COUNT(wr.id)::int AS workflow_run_count,
                       (
                           SELECT active.status::text
                             FROM workflow_runs active
                            WHERE active.source_id = s.id
                              AND active.status NOT IN ('completed', 'failed')
                            ORDER BY active.requested_at DESC, active.id DESC
                            LIMIT 1
                       ) AS active_run_status
                  FROM sources s
                  LEFT JOIN workflow_runs wr ON wr.source_id = s.id
                 WHERE s.file_available
                   AND (%s::source_status IS NULL OR s.status = %s::source_status)
                 GROUP BY s.id
                 ORDER BY s.created_at DESC, s.id DESC
                 LIMIT %s OFFSET %s
                """,
                (source_status, source_status, limit, offset),
            )
            return list(await cursor.fetchall())

    async def count_sources(self, source_status: str | None = None) -> int:
        async with self._connection() as connection:
            cursor = await connection.execute(
                """
                SELECT COUNT(*)::integer AS count
                  FROM sources
                 WHERE file_available
                   AND (%s::source_status IS NULL OR status = %s::source_status)
                """,
                (source_status, source_status),
            )
            row = await cursor.fetchone()
            return int(row["count"]) if row else 0

    async def get_source(self, source_id: UUID) -> WorkflowRunRecord:
        async with self._connection() as connection:
            cursor = await connection.execute(
                """
                SELECT s.id, s.content_hash, s.original_path, s.file_size_bytes,
                       s.modified_at, s.technical_metadata, s.status::text AS status,
                       s.ownership_acknowledged_at, s.created_at, s.updated_at,
                       COUNT(wr.id)::int AS workflow_run_count,
                       (
                           SELECT active.status::text
                             FROM workflow_runs active
                            WHERE active.source_id = s.id
                              AND active.status NOT IN ('completed', 'failed')
                            ORDER BY active.requested_at DESC, active.id DESC
                            LIMIT 1
                       ) AS active_run_status
                  FROM sources s
                  LEFT JOIN workflow_runs wr ON wr.source_id = s.id
                 WHERE s.id = %s
                 GROUP BY s.id
                """,
                (source_id,),
            )
            row = await cursor.fetchone()
            if row is None:
                raise SourceNotFoundError(str(source_id))
            return row

    async def list_source_runs(self, source_id: UUID) -> list[WorkflowRunRecord]:
        async with self._connection() as connection:
            source_cursor = await connection.execute(
                "SELECT id FROM sources WHERE id = %s",
                (source_id,),
            )
            if await source_cursor.fetchone() is None:
                raise SourceNotFoundError(str(source_id))
            cursor = await connection.execute(
                """
                SELECT id, source_id, thread_id, graph_version, config_revision,
                       status::text AS status, current_node, attempt_count,
                       requested_at, ready_at, started_at, finished_at, error,
                       required_action
                  FROM workflow_runs
                 WHERE source_id = %s
                 ORDER BY requested_at DESC, id DESC
                """,
                (source_id,),
            )
            return list(await cursor.fetchall())

    @asynccontextmanager
    async def delete_source_runs(
        self, source_id: UUID, *, lock_key: int, checkpoint_schema: str
    ) -> AsyncIterator[dict[str, Any]]:
        """Clear local clips while retaining publication/analytics history.

        The caller persists a file-cleanup receipt before this transaction commits.
        No media files may be removed until this context exits successfully.
        Publication dependencies remain as metadata; their artifacts are pruned.
        Retained runs are closed with current_node='clips_deleted', never resumed.
        """
        async with self._connection() as connection:
            async with connection.transaction():
                await connection.execute("SET LOCAL lock_timeout = '5s'")
                cursor = await connection.execute(
                    "SELECT pg_try_advisory_xact_lock(%s) AS acquired", (lock_key,)
                )
                lock = await cursor.fetchone()
                if not lock or not lock["acquired"]:
                    raise InvalidWorkflowTransitionError(
                        "The worker is busy. Pause processing and wait for it to stop, "
                        "then delete clips."
                    )
                cursor = await connection.execute(
                    "SELECT id FROM sources WHERE id = %s FOR UPDATE", (source_id,)
                )
                if await cursor.fetchone() is None:
                    raise SourceNotFoundError(str(source_id))
                cursor = await connection.execute(
                    "SELECT id, thread_id, status, current_node FROM workflow_runs "
                    "WHERE source_id = %s ORDER BY id FOR UPDATE",
                    (source_id,),
                )
                runs = list(await cursor.fetchall())
                if any(run["status"] == "running" for run in runs):
                    raise InvalidWorkflowTransitionError(
                        "This source still has a running workflow. Pause it before deleting clips."
                    )
                run_ids = [run["id"] for run in runs]
                cursor = await connection.execute(
                    "SELECT cc.id FROM clip_candidates cc "
                    "JOIN workflow_runs wr ON wr.id = cc.workflow_run_id "
                    "WHERE cc.source_id = %s "
                    "AND wr.current_node IS DISTINCT FROM 'clips_deleted' "
                    "ORDER BY cc.id FOR UPDATE OF cc",
                    (source_id,),
                )
                clips = list(await cursor.fetchall())
                cursor = await connection.execute(
                    "SELECT id, workflow_run_id FROM youtube_uploads "
                    "WHERE workflow_run_id = ANY(%s::uuid[]) ORDER BY id FOR UPDATE",
                    (run_ids,),
                )
                publications = list(await cursor.fetchall())
                preserved_run_ids = {item["workflow_run_id"] for item in publications}
                # Keep every publication receipt, including failed/skipped attempts.
                # Removing the local bytes cancels unfinished publishing work.
                await connection.execute(
                    """
                    UPDATE youtube_uploads
                       SET status = 'skipped', ready_at = NULL,
                           resumable_session_uri_ciphertext = NULL,
                           error = concat_ws(' ', NULLIF(error, ''),
                               'Local clips deleted; pending publication stopped.'),
                           updated_at = now()
                     WHERE workflow_run_id = ANY(%s::uuid[])
                       AND status NOT IN ('published', 'skipped')
                    """,
                    (run_ids,),
                )
                await connection.execute(
                    """
                    UPDATE artifacts SET retained = false, updated_at = now()
                     WHERE workflow_run_id = ANY(%s::uuid[])
                       AND clip_candidate_id IS NOT NULL AND retained = true
                    """,
                    (run_ids,),
                )
                # FK dependencies keep the original title, description, selection,
                # framing and immutable approval binding available for reporting.
                await connection.execute(
                    """
                    DELETE FROM workflow_events e
                     WHERE e.workflow_run_id = ANY(%s::uuid[])
                       AND (NOT EXISTS (
                           SELECT 1 FROM youtube_uploads yu
                            WHERE yu.workflow_run_id = e.workflow_run_id
                       ) OR (e.clip_candidate_id IS NOT NULL AND NOT EXISTS (
                           SELECT 1 FROM youtube_uploads yu
                            WHERE yu.clip_candidate_id = e.clip_candidate_id
                       )))
                    """,
                    (run_ids,),
                )
                await connection.execute(
                    """
                    DELETE FROM artifacts a
                     WHERE a.workflow_run_id = ANY(%s::uuid[])
                       AND NOT EXISTS (
                           SELECT 1 FROM youtube_uploads yu
                            WHERE yu.final_artifact_id = a.id
                       ) AND NOT EXISTS (
                           SELECT 1 FROM clip_candidates cc
                           JOIN youtube_uploads yu ON yu.clip_candidate_id = cc.id
                            WHERE cc.approved_preview_artifact_id = a.id
                       )
                    """,
                    (run_ids,),
                )
                await connection.execute(
                    """
                    DELETE FROM clip_candidates cc
                     WHERE cc.workflow_run_id = ANY(%s::uuid[])
                       AND NOT EXISTS (
                           SELECT 1 FROM youtube_uploads yu WHERE yu.clip_candidate_id = cc.id
                       )
                    """,
                    (run_ids,),
                )
                await connection.execute(
                    """
                    DELETE FROM transcripts t
                     WHERE t.workflow_run_id = ANY(%s::uuid[])
                       AND NOT EXISTS (
                           SELECT 1 FROM clip_candidates cc WHERE cc.transcript_id = t.id
                       )
                    """,
                    (run_ids,),
                )
                for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
                    await connection.execute(
                        sql.SQL("DELETE FROM {}.{} WHERE thread_id = ANY(%s::text[])").format(
                            sql.Identifier(checkpoint_schema), sql.Identifier(table)
                        ),
                        ([run["thread_id"] for run in runs],),
                    )
                await connection.execute(
                    """
                    DELETE FROM workflow_runs wr WHERE wr.source_id = %s
                       AND NOT EXISTS (
                           SELECT 1 FROM youtube_uploads yu WHERE yu.workflow_run_id = wr.id
                       )
                    """,
                    (source_id,),
                )
                await connection.execute(
                    """
                    UPDATE workflow_runs SET status = 'completed', current_node = 'clips_deleted',
                           execution_fence = NULL, ready_at = NULL, required_action = NULL,
                           pending_resume_payload = NULL, pause_requested_at = NULL,
                           last_checkpoint_id = NULL, finished_at = COALESCE(finished_at, now()),
                           state_revision = state_revision + 1, updated_at = now()
                     WHERE source_id = %s AND current_node IS DISTINCT FROM 'clips_deleted'
                    """,
                    (source_id,),
                )
                await connection.execute(
                    "UPDATE sources SET status = 'registered', updated_at = now() WHERE id = %s",
                    (source_id,),
                )
                yield {
                    "sourceId": str(source_id),
                    "deletedRuns": len(runs) - len(preserved_run_ids),
                    "deletedClips": len(clips),
                    "clipIds": [str(c["id"]) for c in clips],
                }

    async def register_discovered_source(
        self,
        *,
        content_hash: str,
        original_path: str,
        file_size_bytes: int,
        modified_at: datetime,
    ) -> bool:
        async with self._connection() as connection:
            async with connection.transaction():
                cursor = await connection.execute(
                    """
                    INSERT INTO sources (
                        content_hash, original_path, file_size_bytes, modified_at,
                        ownership_acknowledged_at, status, technical_metadata
                    )
                    VALUES (%s, %s, %s, %s, now(), 'registered', '{}'::jsonb)
                    ON CONFLICT (content_hash) DO NOTHING
                    RETURNING id
                    """,
                    (content_hash, original_path, file_size_bytes, modified_at),
                )
                inserted = await cursor.fetchone()
                if inserted is not None:
                    return True
                await connection.execute(
                    """
                    UPDATE sources
                       SET original_path = %s, file_size_bytes = %s, modified_at = %s,
                           file_available = true, updated_at = now()
                     WHERE content_hash = %s
                    """,
                    (original_path, file_size_bytes, modified_at, content_hash),
                )
                return False

    async def reconcile_source_files(self, content_hashes: Sequence[str]) -> int:
        """Hide absent source files without deleting dependent workflow history."""
        async with self._connection() as connection:
            async with connection.transaction():
                cursor = await connection.execute(
                    """
                    UPDATE sources SET file_available = false, updated_at = now()
                     WHERE file_available AND NOT (content_hash = ANY(%s::varchar[]))
                    RETURNING id
                    """,
                    (list(content_hashes),),
                )
                return len(await cursor.fetchall())

    async def get_ingestion_inputs(
        self,
        run_id: UUID,
        source_id: UUID,
        execution_fence: int,
    ) -> WorkflowRunRecord:
        async with self._connection() as connection:
            cursor = await connection.execute(
                """
                SELECT s.id, s.content_hash, s.original_path, s.file_size_bytes,
                       s.modified_at, s.technical_metadata,
                       wr.effective_configuration AS configuration
                  FROM workflow_runs wr
                  JOIN sources s ON s.id = wr.source_id
                  JOIN configuration_snapshots cs ON cs.revision = wr.config_revision
                 WHERE wr.id = %s AND wr.source_id = %s
                   AND wr.status = 'running' AND wr.execution_fence = %s
                """,
                (run_id, source_id, execution_fence),
            )
            row = await cursor.fetchone()
            if row is None:
                raise InvalidWorkflowTransitionError(
                    f"Workflow {run_id} no longer owns ingestion work"
                )
            return row

    async def persist_probe(
        self,
        *,
        run_id: UUID,
        source_id: UUID,
        execution_fence: int,
        technical_metadata: Mapping[str, Any],
        artifact_path: str,
        checksum: str,
        configuration_hash: str,
    ) -> None:
        async with self._connection() as connection:
            async with connection.transaction():
                await self._assert_execution_fence(connection, run_id, source_id, execution_fence)
                await connection.execute(
                    """
                    UPDATE sources
                       SET technical_metadata = %s::jsonb, status = 'processing',
                           updated_at = now()
                     WHERE id = %s
                    """,
                    (Jsonb(dict(technical_metadata)), source_id),
                )
                await connection.execute(
                    """
                    INSERT INTO artifacts (
                        workflow_run_id, source_id, artifact_type, path, checksum,
                        producing_stage, configuration_hash, metadata
                    )
                    VALUES (%s, %s, 'source_manifest', %s, %s, 'prober', %s, '{}'::jsonb)
                    ON CONFLICT (
                        workflow_run_id, artifact_type, configuration_hash, path
                    ) DO UPDATE SET checksum = EXCLUDED.checksum,
                                    updated_at = now()
                    """,
                    (run_id, source_id, artifact_path, checksum, configuration_hash),
                )
                await self._append_event(
                    connection,
                    run_id=run_id,
                    source_id=source_id,
                    event_type="source_probed",
                    actor="workflow",
                    payload={"durationMs": technical_metadata.get("durationMs")},
                )

    async def find_cached_transcript(
        self,
        source_id: UUID,
        configuration_hash: str,
    ) -> WorkflowRunRecord | None:
        async with self._connection() as connection:
            cursor = await connection.execute(
                """
                SELECT id, model, language, duration_ms, artifact_path, checksum, word_count
                  FROM transcripts
                 WHERE source_id = %s AND configuration_hash = %s
                 ORDER BY updated_at DESC, created_at DESC, id DESC
                 LIMIT 1
                """,
                (source_id, configuration_hash),
            )
            return await cursor.fetchone()

    async def find_cached_artifact(
        self,
        source_id: UUID,
        artifact_type: str,
        configuration_hash: str,
    ) -> WorkflowRunRecord | None:
        async with self._connection() as connection:
            cursor = await connection.execute(
                """
                SELECT path, checksum
                 FROM artifacts
                 WHERE source_id = %s AND artifact_type = %s
                   AND configuration_hash = %s
                   AND retained = true
                 ORDER BY updated_at DESC, created_at DESC, id DESC
                 LIMIT 1
                """,
                (source_id, artifact_type, configuration_hash),
            )
            return await cursor.fetchone()

    async def persist_analysis_audio(
        self,
        *,
        run_id: UUID,
        source_id: UUID,
        execution_fence: int,
        artifact_path: str,
        checksum: str,
        configuration_hash: str,
        stream_index: int,
        timeline_offset_ms: int,
        cached: bool,
    ) -> None:
        async with self._connection() as connection:
            async with connection.transaction():
                await self._assert_execution_fence(connection, run_id, source_id, execution_fence)
                await connection.execute(
                    """
                    INSERT INTO artifacts (
                        workflow_run_id, source_id, artifact_type, path, checksum,
                        producing_stage, configuration_hash, metadata
                    )
                    VALUES (%s, %s, 'analysis_audio', %s, %s, 'transcriber', %s,
                            %s::jsonb)
                    ON CONFLICT (
                        workflow_run_id, artifact_type, configuration_hash, path
                    ) DO UPDATE SET checksum = EXCLUDED.checksum,
                                    metadata = EXCLUDED.metadata,
                                    updated_at = now()
                    """,
                    (
                        run_id,
                        source_id,
                        artifact_path,
                        checksum,
                        configuration_hash,
                        Jsonb(
                            {
                                "cached": cached,
                                "streamIndex": stream_index,
                                "timelineOffsetMs": timeline_offset_ms,
                            }
                        ),
                    ),
                )
                await self._append_event(
                    connection,
                    run_id=run_id,
                    source_id=source_id,
                    event_type="analysis_audio_prepared",
                    actor="workflow",
                    payload={
                        "cached": cached,
                        "streamIndex": stream_index,
                        "timelineOffsetMs": timeline_offset_ms,
                    },
                )

    async def persist_transcript(
        self,
        *,
        run_id: UUID,
        source_id: UUID,
        execution_fence: int,
        provider: str,
        model: str,
        configuration_hash: str,
        language: object,
        duration_ms: int,
        artifact_path: str,
        checksum: str,
        word_count: int,
        cached: bool,
    ) -> UUID:
        async with self._connection() as connection:
            async with connection.transaction():
                await self._assert_execution_fence(connection, run_id, source_id, execution_fence)
                cursor = await connection.execute(
                    """
                    INSERT INTO transcripts (
                        workflow_run_id, source_id, provider, model, configuration_hash,
                        language, duration_ms, artifact_path, checksum, word_count
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (workflow_run_id, configuration_hash) DO UPDATE
                       SET artifact_path = EXCLUDED.artifact_path,
                           checksum = EXCLUDED.checksum,
                           language = EXCLUDED.language,
                           duration_ms = EXCLUDED.duration_ms,
                           word_count = EXCLUDED.word_count,
                           updated_at = now()
                    RETURNING id
                    """,
                    (
                        run_id,
                        source_id,
                        provider,
                        model,
                        configuration_hash,
                        language,
                        duration_ms,
                        artifact_path,
                        checksum,
                        word_count,
                    ),
                )
                transcript = await cursor.fetchone()
                assert transcript is not None
                await connection.execute(
                    """
                    INSERT INTO artifacts (
                        workflow_run_id, source_id, artifact_type, path, checksum,
                        producing_stage, configuration_hash, metadata
                    )
                    VALUES (%s, %s, 'transcript', %s, %s, 'transcriber', %s, %s::jsonb)
                    ON CONFLICT (
                        workflow_run_id, artifact_type, configuration_hash, path
                    ) DO UPDATE SET checksum = EXCLUDED.checksum,
                                    metadata = EXCLUDED.metadata,
                                    updated_at = now()
                    """,
                    (
                        run_id,
                        source_id,
                        artifact_path,
                        checksum,
                        configuration_hash,
                        Jsonb({"cached": cached}),
                    ),
                )
                await self._append_event(
                    connection,
                    run_id=run_id,
                    source_id=source_id,
                    event_type="transcription_completed",
                    actor="workflow",
                    payload={
                        "transcriptId": str(transcript["id"]),
                        "wordCount": word_count,
                        "cached": cached,
                    },
                )
                return cast(UUID, transcript["id"])

    async def get_analysis_inputs(
        self,
        run_id: UUID,
        source_id: UUID,
        transcript_id: UUID,
        execution_fence: int,
    ) -> WorkflowRunRecord:
        async with self._connection() as connection:
            cursor = await connection.execute(
                """
                SELECT t.id AS transcript_id, t.artifact_path, t.checksum,
                       t.word_count, s.technical_metadata, s.original_path,
                       s.content_hash, s.file_size_bytes,
                       wr.effective_configuration AS configuration
                  FROM workflow_runs wr
                  JOIN sources s ON s.id = wr.source_id
                  JOIN transcripts t ON t.workflow_run_id = wr.id
                 WHERE wr.id = %s AND wr.source_id = %s AND t.id = %s
                   AND wr.status = 'running' AND wr.execution_fence = %s
                """,
                (run_id, source_id, transcript_id, execution_fence),
            )
            row = await cursor.fetchone()
            if row is None:
                raise InvalidWorkflowTransitionError(
                    f"Workflow {run_id} no longer owns analysis work"
                )
            return row

    async def persist_processing_artifact(
        self,
        *,
        run_id: UUID,
        source_id: UUID,
        execution_fence: int,
        artifact_type: str,
        artifact_path: str,
        checksum: str,
        producing_stage: str,
        configuration_hash: str,
        metadata: Mapping[str, Any],
        event_type: str,
        clip_candidate_id: UUID | None = None,
    ) -> UUID:
        async with self._connection() as connection:
            async with connection.transaction():
                await self._assert_execution_fence(connection, run_id, source_id, execution_fence)
                cursor = await connection.execute(
                    """
                    INSERT INTO artifacts (
                        workflow_run_id, source_id, clip_candidate_id, artifact_type,
                        path, checksum, producing_stage, configuration_hash, metadata
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                    ON CONFLICT (
                        workflow_run_id, artifact_type, configuration_hash, path
                    ) DO NOTHING
                    RETURNING id
                    """,
                    (
                        run_id,
                        source_id,
                        clip_candidate_id,
                        artifact_type,
                        artifact_path,
                        checksum,
                        producing_stage,
                        configuration_hash,
                        Jsonb(dict(metadata)),
                    ),
                )
                inserted = await cursor.fetchone()
                if inserted is None:
                    existing_cursor = await connection.execute(
                        """
                        SELECT id, checksum, clip_candidate_id, metadata
                 FROM artifacts
                 WHERE workflow_run_id = %s AND artifact_type = %s
                   AND configuration_hash = %s AND path = %s
                   AND retained = true
                        """,
                        (run_id, artifact_type, configuration_hash, artifact_path),
                    )
                    existing = await existing_cursor.fetchone()
                    if (
                        existing is None
                        or existing["checksum"] != checksum
                        or existing["clip_candidate_id"] != clip_candidate_id
                        or existing["metadata"] != dict(metadata)
                    ):
                        raise InvalidWorkflowTransitionError(
                            "An immutable processing artifact conflicts with existing data"
                        )
                    artifact_id = cast(UUID, existing["id"])
                else:
                    artifact_id = cast(UUID, inserted["id"])
                    await self._append_event(
                        connection,
                        run_id=run_id,
                        source_id=source_id,
                        event_type=event_type,
                        actor="workflow",
                        payload={
                            "artifactId": str(artifact_id),
                            "artifactType": artifact_type,
                            **dict(metadata),
                        },
                        graph_node=producing_stage,
                    )
                if artifact_type == "final_video":
                    if clip_candidate_id is None:
                        raise InvalidWorkflowTransitionError(
                            "A final video must belong to a clip candidate"
                        )
                    candidate_cursor = await connection.execute(
                        """
                        SELECT cc.publication_metadata_revision, wr.graph_version
                          FROM clip_candidates cc
                          JOIN workflow_runs wr ON wr.id = cc.workflow_run_id
                         WHERE cc.id = %s AND cc.workflow_run_id = %s
                           AND cc.review_status = 'approved'
                           AND cc.publication_authorized_at IS NOT NULL
                        """,
                        (clip_candidate_id, run_id),
                    )
                    candidate = await candidate_cursor.fetchone()
                    if candidate is None:
                        raise InvalidWorkflowTransitionError(
                            "A final video is not authorized for publication"
                        )
                    if candidate["graph_version"] == "5.0.0":
                        queued = await connection.execute(
                            """
                            UPDATE youtube_uploads SET final_artifact_id = %s,
                                   status = 'ready', updated_at = now()
                             WHERE clip_candidate_id = %s AND workflow_run_id = %s
                               AND execution_fence = %s
                               AND (final_artifact_id IS NULL OR final_artifact_id = %s)
                            RETURNING id
                            """,
                            (artifact_id, clip_candidate_id, run_id, execution_fence, artifact_id),
                        )
                        if await queued.fetchone() is None:
                            raise InvalidWorkflowTransitionError(
                                "The individual publication lease was lost"
                            )
                        return artifact_id
                    if candidate["graph_version"] != "4.0.0":
                        return artifact_id
                    idempotency_key = hashlib.sha256(
                        (
                            f"{clip_candidate_id}:{artifact_id}:"
                            f"{candidate['publication_metadata_revision']}"
                        ).encode()
                    ).hexdigest()
                    upload_cursor = await connection.execute(
                        """
                        INSERT INTO youtube_uploads (
                            workflow_run_id, clip_candidate_id, final_artifact_id,
                            status, ready_at, idempotency_key
                        )
                        VALUES (%s, %s, %s, 'ready', now(), %s)
                        ON CONFLICT (clip_candidate_id) DO NOTHING
                        RETURNING id
                        """,
                        (run_id, clip_candidate_id, artifact_id, idempotency_key),
                    )
                    upload = await upload_cursor.fetchone()
                    if upload is None:
                        existing_cursor = await connection.execute(
                            """
                            SELECT final_artifact_id, idempotency_key
                              FROM youtube_uploads
                             WHERE clip_candidate_id = %s
                            """,
                            (clip_candidate_id,),
                        )
                        existing = await existing_cursor.fetchone()
                        if (
                            existing is None
                            or existing["final_artifact_id"] != artifact_id
                            or existing["idempotency_key"] != idempotency_key
                        ):
                            raise InvalidWorkflowTransitionError(
                                "The publication record conflicts with the approved final render"
                            )
                    else:
                        await self._append_event(
                            connection,
                            run_id=run_id,
                            source_id=source_id,
                            event_type="publication_queued",
                            actor="workflow",
                            graph_node="finalizer",
                            payload={
                                "youtubeUploadId": str(upload["id"]),
                                "clipCandidateId": str(clip_candidate_id),
                                "finalArtifactId": str(artifact_id),
                            },
                        )
                return artifact_id

    async def find_processing_artifact(
        self,
        run_id: UUID,
        artifact_type: str,
        configuration_hash: str,
        *,
        chunk_ordinal: int | None = None,
        clip_candidate_id: UUID | None = None,
    ) -> WorkflowRunRecord | None:
        async with self._connection() as connection:
            cursor = await connection.execute(
                """
                SELECT id, path, checksum, metadata, configuration_hash,
                       clip_candidate_id
                 FROM artifacts
                 WHERE workflow_run_id = %s AND artifact_type = %s
                   AND configuration_hash = %s
                   AND retained = true
                   AND (%s::integer IS NULL OR (metadata ->> 'chunkOrdinal')::integer = %s)
                   AND (%s::uuid IS NULL OR clip_candidate_id = %s)
                 ORDER BY created_at DESC, id DESC
                 LIMIT 1
                """,
                (
                    run_id,
                    artifact_type,
                    configuration_hash,
                    chunk_ordinal,
                    chunk_ordinal,
                    clip_candidate_id,
                    clip_candidate_id,
                ),
            )
            return await cursor.fetchone()

    async def find_latest_candidate_artifact(
        self,
        run_id: UUID,
        clip_candidate_id: UUID,
        artifact_type: str,
    ) -> WorkflowRunRecord | None:
        async with self._connection() as connection:
            cursor = await connection.execute(
                """
                SELECT id, path, checksum, metadata, configuration_hash,
                       clip_candidate_id
                 FROM artifacts
                 WHERE workflow_run_id = %s AND clip_candidate_id = %s
                   AND artifact_type = %s
                   AND retained = true
                 ORDER BY created_at DESC, id DESC
                 LIMIT 1
                """,
                (run_id, clip_candidate_id, artifact_type),
            )
            return await cursor.fetchone()

    async def get_candidate_artifact(
        self,
        run_id: UUID,
        clip_candidate_id: UUID,
        artifact_id: UUID,
        artifact_type: str,
    ) -> WorkflowRunRecord | None:
        async with self._connection() as connection:
            cursor = await connection.execute(
                """
                SELECT id, path, checksum, metadata, configuration_hash,
                       clip_candidate_id
                 FROM artifacts
                 WHERE id = %s AND workflow_run_id = %s
                   AND clip_candidate_id = %s AND artifact_type = %s
                   AND retained = true
                """,
                (artifact_id, run_id, clip_candidate_id, artifact_type),
            )
            return await cursor.fetchone()

    async def list_processing_artifacts(
        self,
        run_id: UUID,
        artifact_type: str,
        configuration_hash: str,
    ) -> list[WorkflowRunRecord]:
        async with self._connection() as connection:
            cursor = await connection.execute(
                """
                SELECT DISTINCT ON ((metadata ->> 'chunkOrdinal')::integer)
                       id, path, checksum, metadata, clip_candidate_id
                 FROM artifacts
                 WHERE workflow_run_id = %s AND artifact_type = %s
                   AND configuration_hash = %s
                   AND retained = true
                 ORDER BY (metadata ->> 'chunkOrdinal')::integer,
                          created_at DESC, id DESC
                """,
                (run_id, artifact_type, configuration_hash),
            )
            return list(await cursor.fetchall())

    async def persist_candidates(
        self,
        *,
        run_id: UUID,
        source_id: UUID,
        transcript_id: UUID,
        execution_fence: int,
        candidates: Sequence[Mapping[str, Any]],
        render_configuration: Mapping[str, Any],
    ) -> None:
        async with self._connection() as connection:
            async with connection.transaction():
                await self._assert_execution_fence(connection, run_id, source_id, execution_fence)
                existing_cursor = await connection.execute(
                    """
                    SELECT COUNT(*)::integer AS count
                      FROM clip_candidates
                     WHERE workflow_run_id = %s
                    """,
                    (run_id,),
                )
                existing = await existing_cursor.fetchone()
                existing_count = int(existing["count"]) if existing else 0
                if existing_count not in {0, len(candidates)}:
                    raise InvalidWorkflowTransitionError(
                        "The durable candidate set conflicts with deterministic analysis"
                    )
                if existing_count:
                    durable_cursor = await connection.execute(
                        """
                        SELECT transcript_id, ordinal, start_word_index, end_word_index,
                               start_ms, end_ms,
                               transcript_excerpt, selection_reason, hook, topical_tags,
                               provenance, boundary_metadata, render_configuration
                          FROM clip_candidates
                         WHERE workflow_run_id = %s
                         ORDER BY ordinal ASC
                        """,
                        (run_id,),
                    )
                    durable_candidates = list(await durable_cursor.fetchall())
                    for candidate, durable in zip(candidates, durable_candidates, strict=True):
                        expected = (
                            transcript_id,
                            int(candidate["ordinal"]),
                            int(candidate["startWordIndex"]),
                            int(candidate["endWordIndex"]),
                            int(candidate["startMs"]),
                            int(candidate["endMs"]),
                            candidate["transcriptExcerpt"],
                            candidate["selectionReason"],
                            candidate["hook"],
                            candidate["topicalTags"],
                            candidate["provenance"],
                            candidate["boundaryMetadata"],
                            dict(render_configuration),
                        )
                        observed = (
                            durable["transcript_id"],
                            int(durable["ordinal"]),
                            int(durable["start_word_index"]),
                            int(durable["end_word_index"]),
                            int(durable["start_ms"]),
                            int(durable["end_ms"]),
                            durable["transcript_excerpt"],
                            durable["selection_reason"],
                            durable["hook"],
                            durable["topical_tags"],
                            durable["provenance"],
                            durable["boundary_metadata"],
                            durable["render_configuration"],
                        )
                        if observed != expected:
                            raise InvalidWorkflowTransitionError(
                                "A durable candidate conflicts with deterministic analysis"
                            )
                    return
                for candidate in candidates:
                    await connection.execute(
                        """
                        INSERT INTO clip_candidates (
                            workflow_run_id, source_id, transcript_id, ordinal, start_word_index,
                            end_word_index, start_ms, end_ms, transcript_excerpt,
                            selection_reason, hook, topical_tags, provenance,
                            boundary_metadata, render_configuration
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                                %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb)
                        ON CONFLICT (workflow_run_id, ordinal) DO NOTHING
                        """,
                        (
                            run_id,
                            source_id,
                            transcript_id,
                            candidate["ordinal"],
                            candidate["startWordIndex"],
                            candidate["endWordIndex"],
                            candidate["startMs"],
                            candidate["endMs"],
                            candidate["transcriptExcerpt"],
                            candidate["selectionReason"],
                            candidate["hook"],
                            Jsonb(candidate["topicalTags"]),
                            Jsonb(candidate["provenance"]),
                            Jsonb(candidate["boundaryMetadata"]),
                            Jsonb(dict(render_configuration)),
                        ),
                    )
                verified_cursor = await connection.execute(
                    """
                    SELECT COUNT(*)::integer AS count
                      FROM clip_candidates
                     WHERE workflow_run_id = %s
                    """,
                    (run_id,),
                )
                verified = await verified_cursor.fetchone()
                if verified is None or int(verified["count"]) != len(candidates):
                    raise InvalidWorkflowTransitionError("The durable candidate set is incomplete")
                if existing_count == 0:
                    await self._append_event(
                        connection,
                        run_id=run_id,
                        source_id=source_id,
                        event_type="clip_candidates_selected",
                        actor="workflow",
                        graph_node="analyzer",
                        payload={"candidateCount": len(candidates)},
                    )

    async def persist_generated_metadata(
        self,
        *,
        run_id: UUID,
        source_id: UUID,
        execution_fence: int,
        candidate_id: UUID,
        metadata: Mapping[str, Any],
    ) -> None:
        async with self._connection() as connection:
            async with connection.transaction():
                await self._assert_execution_fence(connection, run_id, source_id, execution_fence)
                cursor = await connection.execute(
                    """
                    SELECT publication_metadata, review_status
                      FROM clip_candidates
                     WHERE id = %s AND workflow_run_id = %s AND source_id = %s
                     FOR UPDATE
                    """,
                    (candidate_id, run_id, source_id),
                )
                row = await cursor.fetchone()
                if row is None:
                    raise InvalidWorkflowTransitionError("The metadata candidate is unavailable")
                saved = row["publication_metadata"]
                # Retries and resumed workflows must preserve operator-owned metadata.
                if row["review_status"] != "pending" or "title" in saved or "description" in saved:
                    return
                await connection.execute(
                    """
                    UPDATE clip_candidates
                       SET publication_metadata = %s::jsonb,
                           publication_metadata_revision = publication_metadata_revision + 1,
                           updated_at = now()
                     WHERE id = %s AND workflow_run_id = %s AND source_id = %s
                    """,
                    (Jsonb({**saved, **metadata}), candidate_id, run_id, source_id),
                )
                await self._append_event(
                    connection,
                    run_id=run_id,
                    source_id=source_id,
                    event_type="scene_metadata_generated",
                    actor="workflow",
                    graph_node="previewer",
                    payload={"clipCandidateId": str(candidate_id), "language": "en"},
                )

    async def get_render_candidate(
        self,
        run_id: UUID,
        source_id: UUID,
        execution_fence: int,
        ordinal: int,
        *,
        approved_only: bool,
    ) -> WorkflowRunRecord | None:
        status_clause = "AND cc.review_status = 'approved'" if approved_only else ""
        async with self._connection() as connection:
            cursor = await connection.execute(
                f"""
                SELECT cc.*, s.original_path, s.content_hash, s.file_size_bytes,
                       s.technical_metadata, t.artifact_path AS transcript_artifact_path,
                       t.checksum AS transcript_checksum,
                       wr.effective_configuration AS configuration,
                       COUNT(*) OVER ()::integer AS candidate_count
                  FROM workflow_runs wr
                  JOIN sources s ON s.id = wr.source_id
                  JOIN clip_candidates cc ON cc.workflow_run_id = wr.id
                  JOIN transcripts t ON t.id = cc.transcript_id
                 WHERE wr.id = %s AND wr.source_id = %s
                   AND wr.status = 'running' AND wr.execution_fence = %s
                   {status_clause}
                 ORDER BY cc.ordinal ASC
                 OFFSET %s LIMIT 1
                """,  # noqa: S608 - status fragment is an internal constant
                (run_id, source_id, execution_fence, ordinal),
            )
            return await cursor.fetchone()

    async def list_sample_candidates(
        self, source_id: UUID, *, limit: int = 100, offset: int = 0
    ) -> list[WorkflowRunRecord]:
        """Read candidates without requiring an active production execution fence."""
        async with self._connection() as connection:
            cursor = await connection.execute(
                """
                SELECT cc.id, cc.start_ms, cc.end_ms, cc.transcript_excerpt,
                       cc.publication_metadata, COUNT(*) OVER ()::integer AS total
                  FROM clip_candidates cc
                  JOIN transcripts t ON t.id = cc.transcript_id
                 WHERE cc.source_id = %s
                 ORDER BY cc.created_at DESC, cc.ordinal, cc.id
                 LIMIT %s OFFSET %s
                """,
                (source_id, limit, offset),
            )
            return list(await cursor.fetchall())

    async def get_sample_candidate(
        self, source_id: UUID, candidate_id: UUID
    ) -> WorkflowRunRecord | None:
        async with self._connection() as connection:
            cursor = await connection.execute(
                """
                SELECT cc.*, s.original_path, s.content_hash, s.file_size_bytes,
                       s.technical_metadata, t.artifact_path AS transcript_artifact_path,
                       t.checksum AS transcript_checksum,
                       wr.effective_configuration AS configuration
                  FROM clip_candidates cc
                  JOIN sources s ON s.id = cc.source_id
                  JOIN transcripts t ON t.id = cc.transcript_id
                  JOIN workflow_runs wr ON wr.id = cc.workflow_run_id
                 WHERE cc.source_id = %s AND cc.id = %s
                """,
                (source_id, candidate_id),
            )
            return await cursor.fetchone()

    async def count_render_candidates(
        self,
        run_id: UUID,
        source_id: UUID,
        execution_fence: int,
        *,
        approved_only: bool,
    ) -> int:
        status_clause = "AND cc.review_status = 'approved'" if approved_only else ""
        async with self._connection() as connection:
            cursor = await connection.execute(
                f"""
                SELECT COUNT(*)::integer AS count
                  FROM workflow_runs wr
                  JOIN clip_candidates cc ON cc.workflow_run_id = wr.id
                 WHERE wr.id = %s AND wr.source_id = %s
                   AND wr.status = 'running' AND wr.execution_fence = %s
                   {status_clause}
                """,  # noqa: S608 - status fragment is an internal constant
                (run_id, source_id, execution_fence),
            )
            row = await cursor.fetchone()
            return int(row["count"]) if row else 0

    async def get_run(self, run_id: UUID) -> WorkflowRunRecord:
        async with self._connection() as connection:
            cursor = await connection.execute(
                """
                SELECT id, source_id, thread_id, graph_version, config_revision,
                       status::text AS status, current_node, attempt_count,
                       requested_at, ready_at, started_at, finished_at, error,
                       required_action
                  FROM workflow_runs
                 WHERE id = %s
                """,
                (run_id,),
            )
            row = await cursor.fetchone()
            if row is None:
                raise WorkflowNotFoundError(str(run_id))
            return row

    async def update_progress(
        self,
        run_id: UUID,
        source_id: UUID,
        execution_fence: int,
        current_node: str,
    ) -> None:
        async with self._connection() as connection:
            async with connection.transaction():
                cursor = await connection.execute(
                    """
                    UPDATE workflow_runs
                       SET current_node = %s, state_revision = state_revision + 1,
                           updated_at = now()
                     WHERE id = %s AND source_id = %s
                       AND status = 'running' AND execution_fence = %s
                    RETURNING id
                    """,
                    (current_node, run_id, source_id, execution_fence),
                )
                if await cursor.fetchone() is None:
                    raise InvalidWorkflowTransitionError(
                        f"Workflow {run_id} no longer owns node progress"
                    )
                await self._append_event(
                    connection,
                    run_id=run_id,
                    source_id=source_id,
                    event_type="workflow_node_started",
                    actor="workflow",
                    payload={},
                    graph_node=current_node,
                )

    async def create_run(
        self,
        source_id: UUID,
        graph_version: str,
        config_revision: int,
        effective_configuration: Mapping[str, Any],
    ) -> WorkflowRunRecord:
        run_id = uuid4()
        thread_id = f"workflow-{run_id}"
        async with self._connection() as connection:
            async with connection.transaction():
                source_cursor = await connection.execute(
                    "SELECT id, file_available FROM sources WHERE id = %s FOR UPDATE",
                    (source_id,),
                )
                source = await source_cursor.fetchone()
                if source is None:
                    raise SourceNotFoundError(str(source_id))
                if not source.get("file_available", True):
                    raise InvalidWorkflowTransitionError(
                        "The source file is missing. Restore it and scan the source folder again."
                    )

                active_cursor = await connection.execute(
                    """
                    SELECT id
                      FROM workflow_runs
                     WHERE source_id = %s
                       AND status NOT IN ('completed', 'failed')
                     LIMIT 1
                    """,
                    (source_id,),
                )
                if await active_cursor.fetchone() is not None:
                    raise InvalidWorkflowTransitionError(
                        "Source already has an active workflow run"
                    )

                snapshot_cursor = await connection.execute(
                    "SELECT revision FROM configuration_snapshots WHERE revision = %s FOR SHARE",
                    (config_revision,),
                )
                if await snapshot_cursor.fetchone() is None:
                    raise ConfigurationSnapshotNotFoundError(str(config_revision))

                cursor = await connection.execute(
                    """
                    INSERT INTO workflow_runs (
                        id, source_id, thread_id, graph_version, config_revision,
                        effective_configuration, status, ready_at, requested_at,
                        state_revision
                    )
                    VALUES (%s, %s, %s, %s, %s, %s::jsonb, 'runnable', now(), now(), 1)
                    RETURNING id, source_id, thread_id, graph_version,
                              config_revision, status::text AS status, current_node,
                              attempt_count, requested_at, ready_at, started_at,
                              finished_at, error, required_action
                    """,
                    (
                        run_id,
                        source_id,
                        thread_id,
                        graph_version,
                        config_revision,
                        Jsonb(dict(effective_configuration)),
                    ),
                )
                row = await cursor.fetchone()
                assert row is not None
                await self._refresh_source_status(connection, source_id)
                await self._append_event(
                    connection,
                    run_id=run_id,
                    source_id=source_id,
                    event_type="workflow_requested",
                    actor="operator",
                    payload={
                        "graphVersion": graph_version,
                        "configRevision": config_revision,
                    },
                )
                return row

    async def get_configuration_snapshot(
        self,
        revision: int,
    ) -> Mapping[str, Any]:
        async with self._connection() as connection:
            cursor = await connection.execute(
                "SELECT values FROM configuration_snapshots WHERE revision = %s",
                (revision,),
            )
            row = await cursor.fetchone()
            if row is None:
                raise ConfigurationSnapshotNotFoundError(str(revision))
            return row["values"]

    async def request_action(
        self,
        run_id: UUID,
        action: str,
        *,
        candidate_hard_ceiling: int | None = None,
    ) -> WorkflowRunRecord:
        async with self._connection() as connection:
            async with connection.transaction():
                cursor = await connection.execute(
                    """
                    SELECT id, source_id, status::text AS status, state_revision,
                           required_action
                      FROM workflow_runs
                     WHERE id = %s
                     FOR UPDATE
                    """,
                    (run_id,),
                )
                current = await cursor.fetchone()
                if current is None:
                    raise WorkflowNotFoundError(str(run_id))

                status = current["status"]
                update_parameters: tuple[object, ...] = ()
                if action == "pause" and status == "runnable":
                    update = "status = 'paused', ready_at = NULL, pause_requested_at = now()"
                elif action == "pause" and status == "running":
                    update = "pause_requested_at = now()"
                elif action == "resume" and status == "paused":
                    update = "status = 'runnable', ready_at = now(), pause_requested_at = NULL"
                elif action == "retry" and status == "retryable":
                    update = (
                        "status = 'runnable', ready_at = now(), error = NULL, "
                        "required_action = NULL"
                    )
                elif action == "complete_review" and status == "waiting_for_review":
                    pending_cursor = await connection.execute(
                        """
                        SELECT EXISTS (
                            SELECT 1
                              FROM clip_candidates
                             WHERE workflow_run_id = %s
                               AND review_status = 'pending'
                        ) AS found
                        """,
                        (run_id,),
                    )
                    pending = await pending_cursor.fetchone()
                    if pending is not None and bool(pending["found"]):
                        raise InvalidWorkflowTransitionError(
                            "Resolve every candidate or explicitly reject the remainder "
                            "before completing review"
                        )
                    update = (
                        "status = 'runnable', ready_at = now(), "
                        "pending_resume_payload = "
                        "jsonb_build_object('reviewComplete', true)"
                    )
                elif (
                    action == "confirm_candidate_volume"
                    and status == "user_action_required"
                    and current["required_action"] == "confirm_candidate_volume"
                ):
                    payload: dict[str, object] = {"candidateVolumeConfirmed": True}
                    if candidate_hard_ceiling is not None:
                        if candidate_hard_ceiling < 1:
                            raise InvalidWorkflowTransitionError(
                                "The per-run candidate ceiling must be positive"
                            )
                        payload["candidateHardCeiling"] = candidate_hard_ceiling
                    update = (
                        "status = 'runnable', ready_at = now(), error = NULL, "
                        "required_action = NULL, "
                        "pending_resume_payload = %s::jsonb"
                    )
                    update_parameters = (Jsonb(payload),)
                elif (
                    action == "retry"
                    and status == "user_action_required"
                    and current["required_action"] == "retry"
                ):
                    update = (
                        "status = 'runnable', ready_at = now(), error = NULL, "
                        "required_action = NULL"
                    )
                else:
                    raise InvalidWorkflowTransitionError(
                        f"Cannot {action} workflow in {status} state"
                    )

                updated_cursor = await connection.execute(
                    f"""
                    UPDATE workflow_runs
                       SET {update},
                           state_revision = state_revision + 1,
                           updated_at = now()
                     WHERE id = %s
                    RETURNING id, source_id, thread_id, graph_version,
                              config_revision, status::text AS status, current_node,
                              attempt_count, requested_at, ready_at, started_at,
                              finished_at, error, required_action
                    """,  # noqa: S608 - update fragments are internal constants above
                    (*update_parameters, run_id),
                )
                updated = await updated_cursor.fetchone()
                assert updated is not None
                await self._refresh_source_status(connection, current["source_id"])
                await self._append_event(
                    connection,
                    run_id=run_id,
                    source_id=current["source_id"],
                    event_type=f"workflow_{action}_requested",
                    actor="operator",
                    payload={
                        "previousStatus": status,
                        **(
                            {"candidateHardCeiling": candidate_hard_ceiling}
                            if action == "confirm_candidate_volume"
                            and candidate_hard_ceiling is not None
                            else {}
                        ),
                    },
                )
                return updated

    async def has_running_runs(
        self,
        lock_connection: AsyncConnection[dict[str, Any]],
    ) -> bool:
        cursor = await lock_connection.execute(
            "SELECT EXISTS (SELECT 1 FROM workflow_runs WHERE status = 'running') AS found"
        )
        row = await cursor.fetchone()
        return bool(row and row["found"])

    async def has_active_operation(
        self,
        lock_connection: AsyncConnection[dict[str, Any]],
    ) -> bool:
        cursor = await lock_connection.execute(
            """
            SELECT EXISTS (
                SELECT 1 FROM workflow_operation_claims
                 WHERE operation_name = 'media'
            ) AS found
            """
        )
        row = await cursor.fetchone()
        return bool(row and row["found"])

    async def claim_operation(
        self,
        operation_type: str,
        execution_fence: int,
        lock_connection: AsyncConnection[dict[str, Any]],
    ) -> None:
        cursor = await lock_connection.execute(
            """
            INSERT INTO workflow_operation_claims (
                operation_name, operation_type, execution_fence, claimed_at
            )
            SELECT 'media', %s, %s, now()
             WHERE NOT COALESCE(
                 (SELECT processing_paused FROM workflow_controls WHERE id = 'global'),
                 false
             )
            RETURNING operation_name
            """,
            (operation_type, execution_fence),
        )
        if await cursor.fetchone() is None:
            raise GlobalPauseActiveError("Processing is globally paused")

    async def clear_operation(
        self,
        execution_fence: int,
        lock_connection: AsyncConnection[dict[str, Any]],
    ) -> None:
        cursor = await lock_connection.execute(
            """
            DELETE FROM workflow_operation_claims
             WHERE operation_name = 'media' AND execution_fence = %s
            RETURNING operation_name
            """,
            (execution_fence,),
        )
        if await cursor.fetchone() is None:
            raise InvalidWorkflowTransitionError(
                "The media operation no longer owns its durable claim"
            )

    async def reconcile_abandoned_operations(
        self,
        lock_connection: AsyncConnection[dict[str, Any]],
    ) -> int:
        cursor = await lock_connection.execute(
            "DELETE FROM workflow_operation_claims RETURNING operation_name"
        )
        return len(await cursor.fetchall())

    async def list_artifact_cleanup_candidates(
        self,
        retention_days: int,
        batch_size: int,
        lock_connection: AsyncConnection[dict[str, Any]],
    ) -> list[WorkflowRunRecord]:
        """Return terminal, unreferenced artifact rows that are safe to inspect."""

        cursor = await lock_connection.execute(
            """
            WITH pending_render_runs AS (
                SELECT DISTINCT workflow_run_id FROM youtube_uploads
                 WHERE final_artifact_id IS NULL AND status NOT IN ('published', 'skipped')
            )
            SELECT a.id, a.workflow_run_id, a.source_id, a.path, a.checksum,
                   a.artifact_type, a.created_at
              FROM artifacts a
             JOIN workflow_runs wr ON wr.id = a.workflow_run_id
             WHERE a.retained = true
               AND a.source_id IS NOT NULL
               AND wr.status IN ('completed', 'failed')
               AND wr.id NOT IN (SELECT workflow_run_id FROM pending_render_runs)
               AND a.created_at < now() - (%s * interval '1 day')
               AND NOT EXISTS (
                    SELECT 1
                      FROM clip_candidates cc
                     WHERE cc.approved_preview_artifact_id = a.id
               )
               AND NOT EXISTS (
                    SELECT 1
                      FROM youtube_uploads yu
                     WHERE yu.final_artifact_id = a.id
               )
               AND NOT EXISTS (
                    SELECT 1
                      FROM artifacts sibling
                      JOIN workflow_runs sibling_run
                        ON sibling_run.id = sibling.workflow_run_id
                     WHERE sibling.path = a.path
                       AND sibling.retained = true
                       AND (
                            sibling_run.status NOT IN ('completed', 'failed')
                            OR sibling_run.id IN (SELECT workflow_run_id FROM pending_render_runs)
                            OR sibling.created_at >= now() - (%s * interval '1 day')
                            OR EXISTS (
                                SELECT 1 FROM clip_candidates cc
                                 WHERE cc.approved_preview_artifact_id = sibling.id
                            )
                            OR EXISTS (
                                SELECT 1 FROM youtube_uploads yu
                                 WHERE yu.final_artifact_id = sibling.id
                            )
                       )
               )
             ORDER BY a.created_at ASC, a.id ASC
             LIMIT %s
            """,
            (retention_days, retention_days, batch_size),
        )
        return list(await cursor.fetchall())

    async def lock_artifact_paths_for_cleanup(
        self,
        paths: Sequence[str],
        lock_connection: AsyncConnection[dict[str, Any]],
    ) -> None:
        """Serialize cleanup with review approval for every shared artifact path."""

        if not paths:
            return
        await lock_connection.execute(
            """
            SELECT id
              FROM artifacts
             WHERE path = ANY(%s)
             ORDER BY id
               FOR UPDATE
            """,
            (list(paths),),
        )

    async def mark_artifact_pruned(
        self,
        artifact: WorkflowRunRecord,
        *,
        reason: str,
        lock_connection: AsyncConnection[dict[str, Any]],
    ) -> bool:
        """Retain the immutable row while marking its bytes unavailable."""

        cursor = await lock_connection.execute(
            """
            UPDATE artifacts
               SET retained = false, updated_at = now()
             WHERE id = %s AND retained = true
            RETURNING id
            """,
            (artifact["id"],),
        )
        if await cursor.fetchone() is None:
            return False
        await self._append_event(
            lock_connection,
            run_id=artifact["workflow_run_id"],
            source_id=artifact["source_id"],
            event_type="artifact_pruned",
            actor="operator",
            payload={
                "artifactId": str(artifact["id"]),
                "artifactType": artifact["artifact_type"],
                "path": artifact["path"],
                "reason": reason,
            },
        )
        return True

    async def claim_next_runnable(
        self,
        execution_fence: int,
        lock_connection: AsyncConnection[dict[str, Any]],
    ) -> WorkflowRunRecord | None:
        async with lock_connection.transaction():
            cursor = await lock_connection.execute(
                """
                SELECT id
                  FROM workflow_runs
                 WHERE status IN ('runnable', 'retryable')
                   AND ready_at <= now()
                   AND NOT COALESCE(
                       (SELECT processing_paused
                          FROM workflow_controls
                         WHERE id = 'global'),
                       false
                   )
                 ORDER BY ready_at ASC, requested_at ASC, id ASC
                 FOR UPDATE SKIP LOCKED
                 LIMIT 1
                """
            )
            candidate = await cursor.fetchone()
            if candidate is None:
                return None

            updated_cursor = await lock_connection.execute(
                """
                UPDATE workflow_runs
                   SET status = 'running', started_at = COALESCE(started_at, now()),
                       current_node = COALESCE(current_node, 'prober'),
                       execution_fence = %s,
                       required_action = NULL,
                       attempt_count = attempt_count + 1,
                       state_revision = state_revision + 1, updated_at = now()
                 WHERE id = %s
                RETURNING id, source_id, thread_id, graph_version,
                          config_revision, execution_fence, pending_resume_payload,
                          status::text AS status, current_node, attempt_count,
                          requested_at, ready_at, started_at, finished_at, error
                """,
                (execution_fence, candidate["id"]),
            )
            claimed = await updated_cursor.fetchone()
            assert claimed is not None
            await self._append_event(
                lock_connection,
                run_id=claimed["id"],
                source_id=claimed["source_id"],
                event_type="workflow_started",
                actor="workflow",
                payload={
                    "graphVersion": claimed["graph_version"],
                    "executionFence": execution_fence,
                },
            )
            return claimed

    async def reconcile_abandoned_runs(
        self,
        lock_connection: AsyncConnection[dict[str, Any]],
    ) -> int:
        """Return runs abandoned by a prior lock holder to the durable FIFO."""
        async with lock_connection.transaction():
            cursor = await lock_connection.execute(
                """
                UPDATE workflow_runs
                   SET status = CASE
                           WHEN pause_requested_at IS NOT NULL THEN 'paused'
                           ELSE 'runnable'
                       END::workflow_status,
                       ready_at = CASE
                           WHEN pause_requested_at IS NOT NULL THEN NULL
                           ELSE COALESCE(ready_at, requested_at)
                       END,
                       pause_requested_at = NULL,
                       execution_fence = NULL,
                       error = NULL,
                       state_revision = state_revision + 1,
                       updated_at = now()
                 WHERE status = 'running'
                RETURNING id, source_id, status::text AS status
                """
            )
            recovered = list(await cursor.fetchall())
            for run in recovered:
                await self._append_event(
                    lock_connection,
                    run_id=run["id"],
                    source_id=run["source_id"],
                    event_type=(
                        "workflow_paused_after_interruption"
                        if run["status"] == "paused"
                        else "workflow_recovered_after_interruption"
                    ),
                    actor="workflow",
                    payload={},
                )
            return len(recovered)

    async def mark_deferred(
        self,
        run: WorkflowRunRecord,
        message: str,
        retry_after_seconds: int,
        *,
        current_node: str | None,
        checkpoint_id: str | None,
        lock_connection: AsyncConnection[dict[str, Any]],
    ) -> None:
        async with lock_connection.transaction():
            cursor = await lock_connection.execute(
                """
                UPDATE workflow_runs
                   SET status = 'runnable',
                       ready_at = now() + (%s * interval '1 second'),
                       current_node = %s, last_checkpoint_id = %s,
                       execution_fence = NULL, error = NULL,
                       required_action = NULL, pause_requested_at = NULL,
                       state_revision = state_revision + 1, updated_at = now()
                 WHERE id = %s AND status = 'running' AND execution_fence = %s
                RETURNING id
                """,
                (
                    retry_after_seconds,
                    current_node,
                    checkpoint_id,
                    run["id"],
                    run["execution_fence"],
                ),
            )
            if await cursor.fetchone() is None:
                raise InvalidWorkflowTransitionError(f"Workflow {run['id']} is no longer running")
            await self._append_event(
                lock_connection,
                run_id=run["id"],
                source_id=run["source_id"],
                event_type="workflow_deferred",
                actor="workflow",
                graph_node=current_node,
                payload={
                    "message": message,
                    "retryAfterSeconds": retry_after_seconds,
                },
            )

    async def mark_globally_paused(
        self,
        run: WorkflowRunRecord,
        *,
        current_node: str | None,
        checkpoint_id: str | None,
        lock_connection: AsyncConnection[dict[str, Any]],
    ) -> None:
        async with lock_connection.transaction():
            cursor = await lock_connection.execute(
                """
                UPDATE workflow_runs
                   SET status = CASE
                           WHEN pause_requested_at IS NOT NULL THEN 'paused'
                           ELSE 'runnable'
                       END::workflow_status,
                       ready_at = CASE
                           WHEN pause_requested_at IS NOT NULL THEN NULL
                           ELSE now()
                       END,
                       current_node = %s, last_checkpoint_id = %s,
                       execution_fence = NULL, error = NULL,
                       required_action = NULL, pause_requested_at = NULL,
                       state_revision = state_revision + 1, updated_at = now()
                 WHERE id = %s AND status = 'running' AND execution_fence = %s
                RETURNING status::text AS status
                """,
                (
                    current_node,
                    checkpoint_id,
                    run["id"],
                    run["execution_fence"],
                ),
            )
            updated = await cursor.fetchone()
            if updated is None:
                raise InvalidWorkflowTransitionError(f"Workflow {run['id']} is no longer running")
            await self._append_event(
                lock_connection,
                run_id=run["id"],
                source_id=run["source_id"],
                event_type=(
                    "workflow_paused"
                    if updated["status"] == "paused"
                    else "workflow_globally_paused"
                ),
                actor="workflow",
                graph_node=current_node,
                payload={},
            )

    async def begin_youtube_oauth(self, state_hash: str, expires_at: datetime) -> None:
        async with self._connection() as connection:
            await connection.execute(
                """
                INSERT INTO youtube_oauth_credentials (
                    id, oauth_state_hash, oauth_state_expires_at
                ) VALUES ('default', %s, %s)
                ON CONFLICT (id) DO UPDATE
                    SET oauth_state_hash = EXCLUDED.oauth_state_hash,
                        oauth_state_expires_at = EXCLUDED.oauth_state_expires_at,
                        updated_at = now()
                """,
                (state_hash, expires_at),
            )
            await connection.commit()

    async def consume_youtube_oauth_state(self, state_hash: str) -> None:
        async with self._connection() as connection:
            cursor = await connection.execute(
                """
                UPDATE youtube_oauth_credentials
                   SET oauth_state_hash = NULL, oauth_state_expires_at = NULL,
                       updated_at = now()
                 WHERE id = 'default' AND oauth_state_hash = %s
                   AND oauth_state_expires_at > now()
                RETURNING id
                """,
                (state_hash,),
            )
            if await cursor.fetchone() is None:
                raise InvalidWorkflowTransitionError(
                    "The YouTube OAuth state is invalid or expired"
                )
            await connection.commit()

    async def save_youtube_connection(
        self,
        *,
        refresh_token_ciphertext: str,
        scopes: Sequence[str],
        channel_id: str,
        channel_title: str,
    ) -> None:
        async with self._connection() as connection:
            await connection.execute(
                """
                INSERT INTO youtube_oauth_credentials (
                    id, refresh_token_ciphertext, scopes, channel_id,
                    channel_title, connected_at
                ) VALUES ('default', %s, %s::jsonb, %s, %s, now())
                ON CONFLICT (id) DO UPDATE
                    SET refresh_token_ciphertext = EXCLUDED.refresh_token_ciphertext,
                        scopes = EXCLUDED.scopes,
                        channel_id = EXCLUDED.channel_id,
                        channel_title = EXCLUDED.channel_title,
                        connected_at = now(), updated_at = now()
                """,
                (refresh_token_ciphertext, Jsonb(list(scopes)), channel_id, channel_title),
            )
            await connection.commit()

    async def get_youtube_connection(self) -> WorkflowRunRecord | None:
        async with self._connection() as connection:
            cursor = await connection.execute(
                """
                SELECT refresh_token_ciphertext, scopes, channel_id, channel_title,
                       connected_at, updated_at
                  FROM youtube_oauth_credentials
                 WHERE id = 'default' AND refresh_token_ciphertext IS NOT NULL
                """
            )
            return await cursor.fetchone()

    async def get_publication_queue(
        self,
        run_id: UUID,
        source_id: UUID,
        execution_fence: int,
    ) -> list[WorkflowRunRecord]:
        async with self._connection() as connection:
            await self._assert_execution_fence(connection, run_id, source_id, execution_fence)
            cursor = await connection.execute(
                """
                SELECT yu.*, cc.ordinal, cc.publication_metadata,
                       cc.publication_metadata_revision, a.path AS artifact_path,
                       a.checksum AS artifact_checksum
                  FROM youtube_uploads yu
                  JOIN clip_candidates cc ON cc.id = yu.clip_candidate_id
                  JOIN artifacts a ON a.id = yu.final_artifact_id
                 WHERE yu.workflow_run_id = %s
                 ORDER BY cc.ordinal ASC, yu.id ASC
                """,
                (run_id,),
            )
            return list(await cursor.fetchall())

    async def get_oldest_pending_upload_id(self) -> UUID | None:
        async with self._connection() as connection:
            cursor = await connection.execute(
                """
                SELECT id
                  FROM youtube_uploads
                 WHERE status NOT IN ('published', 'user_action_required', 'failed', 'skipped')
                 ORDER BY created_at ASC, id ASC
                 LIMIT 1
                """
            )
            row = await cursor.fetchone()
            return cast(UUID, row["id"]) if row else None

    async def claim_individual_publication(
        self, execution_fence: int, connection: AsyncConnection[dict[str, Any]]
    ) -> WorkflowRunRecord | None:
        """Claim only the head of the global approval queue under the media lock."""
        async with connection.transaction():
            cursor = await connection.execute(
                """
                SELECT yu.*, wr.source_id, wr.graph_version,
                       (yu.ready_at IS NULL OR yu.ready_at <= now()) AS due
                  FROM youtube_uploads yu JOIN workflow_runs wr ON wr.id = yu.workflow_run_id
                 WHERE yu.status NOT IN ('published', 'skipped', 'failed', 'user_action_required')
                 ORDER BY yu.created_at, yu.id LIMIT 1 FOR UPDATE OF yu
                """
            )
            row = await cursor.fetchone()
            if not row or row["graph_version"] != "5.0.0" or not row["due"]:
                return None
            await connection.execute(
                "UPDATE youtube_uploads SET execution_fence = %s WHERE id = %s",
                (execution_fence, row["id"]),
            )
            return {**row, "execution_fence": execution_fence}

    async def finish_individual_publication_step(
        self,
        upload: WorkflowRunRecord,
        *,
        delay: int = 0,
        error: str | None = None,
        status: str | None = None,
    ) -> None:
        async with self._connection() as connection:
            async with connection.transaction():
                cursor = await connection.execute(
                    """
                    UPDATE youtube_uploads
                       SET status = COALESCE(%s::upload_status, status),
                           error = COALESCE(%s, error),
                           response_metadata = CASE WHEN %s::text IS NOT NULL
                               THEN response_metadata || jsonb_build_object(
                                   'resumeStatus', CASE
                                       WHEN status IN (
                                           'retryable', 'user_action_required', 'failed')
                                       THEN COALESCE(response_metadata->>'resumeStatus', CASE
                                           WHEN youtube_video_id IS NOT NULL
                                               THEN 'private_processing'
                                           WHEN resumable_session_uri_ciphertext IS NOT NULL
                                               THEN 'uploading'
                                           WHEN final_artifact_id IS NOT NULL THEN 'ready'
                                           ELSE 'awaiting_final_render' END)
                                       ELSE status::text END)
                               ELSE response_metadata END,
                           ready_at = now() + make_interval(secs => %s),
                           execution_fence = NULL, updated_at = now()
                     WHERE id = %s AND execution_fence = %s
                    RETURNING id
                    """,
                    (status, error, status, delay, upload["id"], upload["execution_fence"]),
                )
                if await cursor.fetchone() is None:
                    raise InvalidWorkflowTransitionError("The publication lease was lost")

    async def retry_youtube_upload(self, upload_id: UUID) -> WorkflowRunRecord:
        async with self._connection() as connection:
            async with connection.transaction():
                cursor = await connection.execute(
                    """
                    UPDATE youtube_uploads yu
                       SET status = CASE WHEN final_artifact_id IS NULL
                               THEN 'awaiting_final_render' ELSE 'retryable' END::upload_status,
                           ready_at = now(), error = NULL, execution_fence = NULL,
                           updated_at = now()
                      FROM workflow_runs wr
                     WHERE yu.id = %s AND wr.id = yu.workflow_run_id AND wr.graph_version = '5.0.0'
                       AND wr.current_node IS DISTINCT FROM 'clips_deleted'
                       AND yu.status IN ('user_action_required', 'failed', 'retryable')
                    RETURNING yu.workflow_run_id, wr.source_id
                    """,
                    (upload_id,),
                )
                row = await cursor.fetchone()
                if row is None:
                    raise InvalidWorkflowTransitionError(
                        "This individual publication cannot be retried"
                    )
                await self._append_event(
                    connection,
                    run_id=row["workflow_run_id"],
                    source_id=row["source_id"],
                    event_type="youtube_publication_retry_requested",
                    actor="operator",
                    payload={"youtubeUploadId": str(upload_id)},
                )
        return await self.get_run(row["workflow_run_id"])

    async def claim_availability_checks(
        self,
        upload_id: UUID | None = None,
    ) -> list[WorkflowRunRecord]:
        """Lease only observation work, independently of graph execution fences."""
        token = uuid4()
        async with self._connection() as connection:
            cursor = await connection.execute(
                """
                WITH due AS (
                    SELECT id FROM youtube_uploads
                     WHERE youtube_video_id IS NOT NULL
                       AND ((%s::uuid IS NULL AND status = 'published'
                             AND availability_check_after <= now())
                            OR (id = %s AND (availability_check_token IS NULL
                                            OR availability_check_after <= now())
                                AND (viewing_availability ->> 'checkedAt' IS NULL
                                     OR (viewing_availability ->> 'checkedAt')::timestamptz
                                        <= now() - interval '30 seconds')))
                     ORDER BY availability_check_after, id
                     LIMIT 50 FOR UPDATE SKIP LOCKED
                )
                UPDATE youtube_uploads yu
                   SET availability_check_token = %s,
                       availability_check_after = now() + interval '5 minutes'
                  FROM due WHERE yu.id = due.id
                RETURNING yu.id, yu.youtube_video_id, yu.published_at, yu.created_at,
                          yu.viewing_availability, yu.availability_check_token
                """,
                (upload_id, upload_id, token),
            )
            rows: list[WorkflowRunRecord] = list(await cursor.fetchall())
            if upload_id is not None and not rows:
                cursor = await connection.execute(
                    "SELECT id FROM youtube_uploads WHERE id = %s",
                    (upload_id,),
                )
                if await cursor.fetchone() is None:
                    raise WorkflowNotFoundError("Publication not found")
                raise InvalidWorkflowTransitionError(
                    "Availability is being checked, was checked in the last 30 seconds, "
                    "or has not uploaded"
                )
            await connection.commit()
            return rows

    async def save_viewing_availability(
        self,
        upload: Mapping[str, Any],
        availability: Mapping[str, Any],
        delay_seconds: int,
    ) -> bool:
        async with self._connection() as connection:
            cursor = await connection.execute(
                """
                UPDATE youtube_uploads
                   SET viewing_availability = %s,
                       availability_check_after = now() + %s * interval '1 second',
                       availability_check_token = NULL
                 WHERE id = %s AND youtube_video_id = %s AND availability_check_token = %s
                RETURNING id
                """,
                (
                    Jsonb(dict(availability)),
                    delay_seconds,
                    upload["id"],
                    upload["youtube_video_id"],
                    upload["availability_check_token"],
                ),
            )
            saved = await cursor.fetchone() is not None
            await connection.commit()
            return saved

    async def list_published_uploads_for_analytics(self) -> list[WorkflowRunRecord]:
        async with self._connection() as connection:
            cursor = await connection.execute(
                """
                SELECT yu.id, yu.workflow_run_id, yu.youtube_video_id,
                       yu.published_at, wr.source_id
                  FROM youtube_uploads yu
                  JOIN workflow_runs wr ON wr.id = yu.workflow_run_id
                 WHERE yu.status = 'published'
                   AND yu.youtube_video_id IS NOT NULL
                   AND yu.published_at IS NOT NULL
                 ORDER BY yu.published_at ASC, yu.id ASC
                """
            )
            return list(await cursor.fetchall())

    async def record_analytics_snapshots(
        self,
        snapshots: Sequence[Mapping[str, Any]],
        retrieved_at: datetime,
    ) -> int:
        async with self._connection() as connection:
            async with connection.transaction():
                for snapshot in snapshots:
                    await connection.execute(
                        """
                        INSERT INTO analytics_snapshots (
                            youtube_upload_id, retrieved_at, metrics
                        )
                        VALUES (%s, %s, %s)
                        ON CONFLICT (youtube_upload_id, retrieved_at) DO UPDATE
                            SET metrics = EXCLUDED.metrics
                        """,
                        (
                            snapshot["id"],
                            retrieved_at,
                            Jsonb(dict(snapshot["metrics"])),
                        ),
                    )
                    await self._append_event(
                        connection,
                        run_id=snapshot["workflow_run_id"],
                        source_id=snapshot["source_id"],
                        event_type="youtube_analytics_synced",
                        actor="operator",
                        graph_node=None,
                        payload={
                            "youtubeUploadId": str(snapshot["id"]),
                            "youtubeVideoId": str(snapshot["youtube_video_id"]),
                            "retrievedAt": retrieved_at.isoformat(),
                        },
                    )
                return len(snapshots)

    async def skip_youtube_upload(self, upload_id: UUID) -> WorkflowRunRecord:
        async with self._connection() as connection:
            async with connection.transaction():
                cursor = await connection.execute(
                    """
                    SELECT yu.id, yu.workflow_run_id, yu.clip_candidate_id,
                           wr.source_id, wr.status::text AS run_status,
                           wr.required_action, wr.graph_version
                      FROM youtube_uploads yu
                      JOIN workflow_runs wr ON wr.id = yu.workflow_run_id
                     WHERE yu.id = %s
                       AND yu.status IN ('user_action_required', 'failed')
                     FOR UPDATE OF yu, wr
                    """,
                    (upload_id,),
                )
                upload = await cursor.fetchone()
                if upload is None:
                    raise InvalidWorkflowTransitionError(
                        "Only a terminal publication attempt can be skipped"
                    )
                if upload.get("graph_version") == "5.0.0":
                    await connection.execute(
                        "UPDATE youtube_uploads SET status = 'skipped', ready_at = NULL, "
                        "execution_fence = NULL, error = NULL, updated_at = now() WHERE id = %s",
                        (upload_id,),
                    )
                    await self._append_event(
                        connection,
                        run_id=upload["workflow_run_id"],
                        source_id=upload["source_id"],
                        event_type="youtube_publication_skipped",
                        actor="operator",
                        payload={"youtubeUploadId": str(upload_id)},
                    )
                    return await self.get_run(upload["workflow_run_id"])
                if (
                    upload["run_status"] != "user_action_required"
                    or upload["required_action"] != "retry"
                ):
                    raise InvalidWorkflowTransitionError(
                        "The publication workflow is not awaiting operator resolution"
                    )
                await connection.execute(
                    """
                    UPDATE youtube_uploads
                       SET status = 'skipped', updated_at = now()
                     WHERE id = %s
                    """,
                    (upload_id,),
                )
                run_cursor = await connection.execute(
                    """
                    UPDATE workflow_runs
                       SET status = 'runnable', ready_at = now(), error = NULL,
                           required_action = NULL, state_revision = state_revision + 1,
                           updated_at = now()
                     WHERE id = %s AND status = 'user_action_required'
                    RETURNING id, source_id, thread_id, graph_version,
                              config_revision, status::text AS status, current_node,
                              attempt_count, requested_at, ready_at, started_at,
                              finished_at, error, required_action
                    """,
                    (upload["workflow_run_id"],),
                )
                run = await run_cursor.fetchone()
                if run is None:
                    raise InvalidWorkflowTransitionError(
                        "The publication workflow state changed before the skip was recorded"
                    )
                await self._append_event(
                    connection,
                    run_id=upload["workflow_run_id"],
                    source_id=upload["source_id"],
                    event_type="youtube_publication_skipped",
                    actor="operator",
                    graph_node="publisher",
                    payload={
                        "youtubeUploadId": str(upload_id),
                        "clipCandidateId": str(upload["clip_candidate_id"]),
                    },
                )
                return run

    async def update_youtube_upload(
        self,
        *,
        upload_id: UUID,
        run_id: UUID,
        source_id: UUID,
        execution_fence: int,
        status: str,
        response_metadata: Mapping[str, Any],
        session_uri_ciphertext: str | None = None,
        youtube_video_id: str | None = None,
        error: str | None = None,
        reconciled: bool = False,
        published: bool = False,
        event_type: str,
    ) -> None:
        async with self._connection() as connection:
            async with connection.transaction():
                await self._assert_execution_fence(connection, run_id, source_id, execution_fence)
                cursor = await connection.execute(
                    """
                    UPDATE youtube_uploads
                       SET status = %s::upload_status,
                           resumable_session_uri_ciphertext = %s,
                           youtube_video_id = COALESCE(%s, youtube_video_id),
                           response_metadata = %s::jsonb,
                           last_reconciled_at = CASE WHEN %s THEN now()
                                                     ELSE last_reconciled_at END,
                           published_at = CASE WHEN %s THEN now() ELSE published_at END,
                           error = %s, updated_at = now()
                     WHERE id = %s AND workflow_run_id = %s
                    RETURNING clip_candidate_id
                    """,
                    (
                        status,
                        session_uri_ciphertext,
                        youtube_video_id,
                        Jsonb(dict(response_metadata)),
                        reconciled,
                        published,
                        error[:4000] if error else None,
                        upload_id,
                        run_id,
                    ),
                )
                updated = await cursor.fetchone()
                if updated is None:
                    raise InvalidWorkflowTransitionError(
                        "The YouTube upload record no longer belongs to this run"
                    )
                await self._append_event(
                    connection,
                    run_id=run_id,
                    source_id=source_id,
                    event_type=event_type,
                    actor="workflow",
                    graph_node="publisher",
                    payload={
                        "youtubeUploadId": str(upload_id),
                        "clipCandidateId": str(updated["clip_candidate_id"]),
                        "status": status,
                        "youtubeVideoId": youtube_video_id,
                    },
                )

    async def mark_waiting_for_review(
        self,
        run: WorkflowRunRecord,
        *,
        current_node: str | None,
        checkpoint_id: str | None,
        lock_connection: AsyncConnection[dict[str, Any]] | None = None,
    ) -> None:
        await self._set_terminal_state(
            run,
            status="waiting_for_review",
            event_type="review_required",
            finished=False,
            current_node=current_node,
            checkpoint_id=checkpoint_id,
            clear_pending_resume=True,
            lock_connection=lock_connection,
        )

    async def mark_paused(
        self,
        run: WorkflowRunRecord,
        *,
        current_node: str | None,
        checkpoint_id: str | None,
        lock_connection: AsyncConnection[dict[str, Any]] | None = None,
    ) -> None:
        await self._set_terminal_state(
            run,
            status="paused",
            event_type="workflow_paused",
            finished=False,
            current_node=current_node,
            checkpoint_id=checkpoint_id,
            clear_pending_resume=False,
            lock_connection=lock_connection,
        )

    async def mark_completed(
        self,
        run: WorkflowRunRecord,
        *,
        current_node: str | None,
        checkpoint_id: str | None,
        lock_connection: AsyncConnection[dict[str, Any]] | None = None,
    ) -> None:
        await self._set_terminal_state(
            run,
            status="completed",
            event_type="workflow_completed",
            finished=True,
            current_node=current_node,
            checkpoint_id=checkpoint_id,
            clear_pending_resume=True,
            lock_connection=lock_connection,
        )

    async def mark_retryable(
        self,
        run: WorkflowRunRecord,
        error: str,
        *,
        current_node: str | None,
        checkpoint_id: str | None,
        lock_connection: AsyncConnection[dict[str, Any]] | None = None,
    ) -> None:
        await self._set_terminal_state(
            run,
            status="retryable",
            event_type="workflow_failed_retryable",
            finished=False,
            current_node=current_node,
            checkpoint_id=checkpoint_id,
            clear_pending_resume=False,
            error=error[:4000],
            lock_connection=lock_connection,
        )

    async def mark_user_action_required(
        self,
        run: WorkflowRunRecord,
        error: str,
        *,
        required_action: str,
        current_node: str | None,
        checkpoint_id: str | None,
        clear_pending_resume: bool = True,
        lock_connection: AsyncConnection[dict[str, Any]] | None = None,
    ) -> None:
        await self._set_terminal_state(
            run,
            status="user_action_required",
            event_type="workflow_user_action_required",
            finished=False,
            current_node=current_node,
            checkpoint_id=checkpoint_id,
            clear_pending_resume=clear_pending_resume,
            error=error[:4000],
            required_action=required_action,
            lock_connection=lock_connection,
        )

    async def mark_failed(
        self,
        run: WorkflowRunRecord,
        error: str,
        *,
        current_node: str | None,
        checkpoint_id: str | None,
        lock_connection: AsyncConnection[dict[str, Any]] | None = None,
    ) -> None:
        await self._set_terminal_state(
            run,
            status="failed",
            event_type="workflow_failed_permanent",
            finished=True,
            current_node=current_node,
            checkpoint_id=checkpoint_id,
            clear_pending_resume=True,
            error=error[:4000],
            lock_connection=lock_connection,
        )

    async def _set_terminal_state(
        self,
        run: WorkflowRunRecord,
        *,
        status: str,
        event_type: str,
        finished: bool,
        current_node: str | None,
        checkpoint_id: str | None,
        clear_pending_resume: bool,
        error: str | None = None,
        required_action: str | None = None,
        lock_connection: AsyncConnection[dict[str, Any]] | None = None,
    ) -> None:
        if lock_connection is None:
            async with self._connection() as connection:
                await self._set_terminal_state_on_connection(
                    connection,
                    run=run,
                    status=status,
                    event_type=event_type,
                    finished=finished,
                    current_node=current_node,
                    checkpoint_id=checkpoint_id,
                    clear_pending_resume=clear_pending_resume,
                    error=error,
                    required_action=required_action,
                )
            return
        await self._set_terminal_state_on_connection(
            lock_connection,
            run=run,
            status=status,
            event_type=event_type,
            finished=finished,
            current_node=current_node,
            checkpoint_id=checkpoint_id,
            clear_pending_resume=clear_pending_resume,
            error=error,
            required_action=required_action,
        )

    async def _set_terminal_state_on_connection(
        self,
        connection: AsyncConnection[dict[str, Any]],
        *,
        run: WorkflowRunRecord,
        status: str,
        event_type: str,
        finished: bool,
        current_node: str | None,
        checkpoint_id: str | None,
        clear_pending_resume: bool,
        error: str | None,
        required_action: str | None,
    ) -> None:
        async with connection.transaction():
            cursor = await connection.execute(
                """
                    UPDATE workflow_runs
                       SET status = CASE
                               WHEN pause_requested_at IS NOT NULL THEN 'paused'
                               ELSE %s::workflow_status
                           END,
                           ready_at = NULL,
                           current_node = %s, last_checkpoint_id = %s,
                           error = CASE
                               WHEN pause_requested_at IS NOT NULL THEN error
                               ELSE %s
                           END,
                           required_action = CASE
                               WHEN pause_requested_at IS NOT NULL THEN required_action
                               ELSE %s
                           END,
                           pause_requested_at = NULL,
                           pending_resume_payload = CASE
                               WHEN %s THEN NULL
                               ELSE pending_resume_payload
                           END,
                           finished_at = CASE
                               WHEN pause_requested_at IS NULL AND %s THEN now()
                               ELSE finished_at
                           END,
                           state_revision = state_revision + 1, updated_at = now()
                     WHERE id = %s AND status = 'running' AND execution_fence = %s
                     RETURNING status::text AS status
                    """,
                (
                    status,
                    current_node,
                    checkpoint_id,
                    error,
                    required_action,
                    clear_pending_resume,
                    finished,
                    run["id"],
                    run["execution_fence"],
                ),
            )
            updated = await cursor.fetchone()
            if updated is None:
                raise InvalidWorkflowTransitionError(f"Workflow {run['id']} is no longer running")
            actual_status = updated["status"]
            actual_event_type = "workflow_paused" if actual_status == "paused" else event_type
            await self._refresh_source_status(connection, run["source_id"])
            await self._append_event(
                connection,
                run_id=run["id"],
                source_id=run["source_id"],
                event_type=actual_event_type,
                actor="workflow",
                payload=(
                    {"error": error, "requiredAction": required_action}
                    if error and actual_status != "paused"
                    else {}
                ),
            )

    async def _refresh_source_status(
        self,
        connection: AsyncConnection[dict[str, Any]],
        source_id: UUID,
    ) -> None:
        await connection.execute(
            "SELECT id FROM sources WHERE id = %s FOR UPDATE",
            (source_id,),
        )
        await connection.execute(
            """
            UPDATE sources AS source
               SET status = CASE
                       WHEN EXISTS (
                           SELECT 1
                             FROM workflow_runs AS run
                            WHERE run.source_id = source.id
                              AND run.status NOT IN ('completed', 'failed')
                       ) THEN 'processing'::source_status
                       ELSE COALESCE(
                           (
                               SELECT CASE run.status
                                       WHEN 'completed' THEN 'completed'::source_status
                                       WHEN 'failed' THEN 'failed'::source_status
                                   END
                                 FROM workflow_runs AS run
                                WHERE run.source_id = source.id
                                  AND run.status IN ('completed', 'failed')
                                ORDER BY run.requested_at DESC, run.id DESC
                                LIMIT 1
                           ),
                           source.status
                       )
                   END,
                   updated_at = now()
             WHERE source.id = %s
            """,
            (source_id,),
        )

    async def _assert_execution_fence(
        self,
        connection: AsyncConnection[dict[str, Any]],
        run_id: UUID,
        source_id: UUID,
        execution_fence: int,
    ) -> None:
        cursor = await connection.execute(
            """
            SELECT 1
              FROM workflow_runs
             WHERE id = %s AND source_id = %s
               AND status = 'running' AND execution_fence = %s
             FOR UPDATE
            """,
            (run_id, source_id, execution_fence),
        )
        if await cursor.fetchone() is None:
            raise InvalidWorkflowTransitionError(f"Workflow {run_id} no longer owns ingestion work")

    async def _append_event(
        self,
        connection: AsyncConnection[dict[str, Any]],
        *,
        run_id: UUID,
        source_id: UUID,
        event_type: str,
        actor: str,
        payload: Mapping[str, Any],
        graph_node: str | None = None,
    ) -> None:
        await connection.execute(
            """
            INSERT INTO workflow_events (
                workflow_run_id, source_id, graph_node, event_type, actor, payload,
                occurred_at
            )
            VALUES (%s, %s, %s, %s, %s, %s::jsonb, now())
            """,
            (run_id, source_id, graph_node, event_type, actor, Jsonb(dict(payload))),
        )


def serialize_run(record: WorkflowRunRecord) -> dict[str, Any]:
    def iso(value: datetime | None) -> str | None:
        if value is None:
            return None
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")

    return {
        "id": str(record["id"]),
        "sourceId": str(record["source_id"]),
        "threadId": record["thread_id"],
        "graphVersion": record["graph_version"],
        "configRevision": record["config_revision"],
        "status": record["status"],
        "currentNode": record["current_node"],
        "attemptCount": record["attempt_count"],
        "requestedAt": iso(record["requested_at"]),
        "readyAt": iso(record["ready_at"]),
        "startedAt": iso(record["started_at"]),
        "finishedAt": iso(record["finished_at"]),
        "error": record["error"],
        "requiredAction": record.get("required_action"),
    }


def serialize_source(record: WorkflowRunRecord) -> dict[str, Any]:
    def iso(value: datetime) -> str:
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")

    return {
        "id": str(record["id"]),
        "contentHash": record["content_hash"],
        "originalPath": record["original_path"],
        "fileSizeBytes": str(record["file_size_bytes"]),
        "modifiedAt": iso(record["modified_at"]),
        "technicalMetadata": record["technical_metadata"],
        "status": record["status"],
        "activeRunStatus": record.get("active_run_status"),
        "ownershipAcknowledgedAt": iso(record["ownership_acknowledged_at"]),
        "workflowRunCount": record["workflow_run_count"],
        "createdAt": iso(record["created_at"]),
        "updatedAt": iso(record["updated_at"]),
    }
