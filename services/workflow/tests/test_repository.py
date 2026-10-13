from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

import greenlight_workflow.repository as repository_module
from greenlight_workflow.repository import (
    InvalidWorkflowTransitionError,
    SourceNotFoundError,
    WorkflowRepository,
    serialize_run,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked", ["busy", "missing", "running", None])
async def test_source_reset_is_scoped_and_blocks_unsafe_states(blocked):
    from psycopg.sql import Composable

    repository = WorkflowRepository("postgresql://unused")
    source_id, run_id, clip_id = uuid4(), uuid4(), uuid4()

    class ResetConnection(FakeConnection):
        async def execute(self, query, parameters=None):
            query = query.as_string() if isinstance(query, Composable) else query
            self.calls.append((query, parameters))
            if "pg_try_advisory_xact_lock" in query:
                return ResultCursor({"acquired": blocked != "busy"})
            if query.startswith("SELECT id FROM sources"):
                return ResultCursor(None if blocked == "missing" else {"id": source_id})
            if query.startswith("SELECT id, thread_id"):
                return ResultCursor(
                    {
                        "id": run_id,
                        "thread_id": f"workflow-{run_id}",
                        "status": "running" if blocked == "running" else "waiting_for_review",
                    }
                )
            if query.startswith("SELECT cc.id FROM clip_candidates"):
                return ResultCursor({"id": clip_id})
            return ResultCursor(None)

    connection = ResetConnection()

    @asynccontextmanager
    async def fake_connection():
        yield connection

    repository._connection = fake_connection

    async def reset():
        async with repository.delete_source_runs(
            source_id, lock_key=123, checkpoint_schema="langgraph"
        ) as result:
            assert result["clipIds"] == [str(clip_id)]
            assert result["deletedRuns"] == 1

    if blocked:
        with pytest.raises(
            SourceNotFoundError if blocked == "missing" else InvalidWorkflowTransitionError
        ):
            await reset()
        assert not any(q.lstrip().startswith("DELETE") for q, _ in connection.calls)
    else:
        await reset()
        deletes = [(q.lstrip(), p) for q, p in connection.calls if q.lstrip().startswith("DELETE")]
        assert len(deletes) == 8
        for query, params in deletes:
            assert "WHERE" in query
            assert params in (([run_id],), ([f"workflow-{run_id}"],), (source_id,))
            assert not any(
                name in query
                for name in (
                    "configuration_snapshots",
                    "youtube_oauth_credentials",
                    "DELETE FROM sources",
                    "DELETE FROM youtube_uploads",
                    "DELETE FROM analytics_snapshots",
                )
            )


class EmptyCursor:
    async def fetchone(self) -> None:
        return None


class ResultCursor:
    def __init__(self, row: dict[str, Any] | None) -> None:
        self.row = row

    async def fetchone(self) -> dict[str, Any] | None:
        return self.row

    async def fetchall(self) -> list[dict[str, Any]]:
        return [self.row] if self.row is not None else []


class FakeTransaction:
    def __init__(self, connection: FakeConnection) -> None:
        self.connection = connection

    async def __aenter__(self) -> None:
        self.connection.transaction_entries += 1
        return None

    async def __aexit__(self, *_args: object) -> None:
        return None


class FakeConnection:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []
        self.transaction_entries = 0

    def transaction(self) -> FakeTransaction:
        return FakeTransaction(self)

    async def execute(self, query: str, parameters: object) -> EmptyCursor:
        self.calls.append((query, parameters))
        return EmptyCursor()

    async def commit(self) -> None:
        return None


class ScriptedConnection(FakeConnection):
    def __init__(self, rows: list[dict[str, Any] | None]) -> None:
        super().__init__()
        self.rows = iter(rows)

    async def execute(
        self,
        query: str,
        parameters: object = None,
    ) -> ResultCursor:
        self.calls.append((query, parameters))
        return ResultCursor(next(self.rows))


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["new", "saved", "approved", "lost_fence"])
async def test_generated_metadata_is_fenced_and_preserves_saved_decisions(mode) -> None:
    repository = WorkflowRepository("postgresql://unused")
    run_id, source_id, candidate_id = uuid4(), uuid4(), uuid4()
    saved = {"categoryId": "22", "madeForKids": True}
    if mode == "saved":
        saved["title"] = "Operator edit"
    connection = ScriptedConnection(
        [
            None if mode == "lost_fence" else {"owned": 1},
            {
                "publication_metadata": saved,
                "review_status": "approved" if mode == "approved" else "pending",
            },
            None,
            None,
        ]
    )

    @asynccontextmanager
    async def fake_connection():
        yield connection

    repository._connection = fake_connection
    metadata = {"title": "English title", "description": "English description", "tags": ["scene"]}
    if mode == "lost_fence":
        with pytest.raises(InvalidWorkflowTransitionError):
            await repository.persist_generated_metadata(
                run_id=run_id,
                source_id=source_id,
                candidate_id=candidate_id,
                execution_fence=73,
                metadata=metadata,
            )
    else:
        await repository.persist_generated_metadata(
            run_id=run_id,
            source_id=source_id,
            candidate_id=candidate_id,
            execution_fence=73,
            metadata=metadata,
        )
    assert connection.transaction_entries == 1
    assert "execution_fence = %s" in connection.calls[0][0]
    if mode != "new":
        assert not any("UPDATE" in query and "SET" in query for query, _ in connection.calls)
    else:
        query, params = connection.calls[2]
        assert "publication_metadata_revision = publication_metadata_revision + 1" in query
        assert "review_revision" not in query and "publication_authorized_at" not in query
        assert params[0].obj == {**saved, **metadata}
        assert params[1:] == (candidate_id, run_id, source_id)
        assert "scene_metadata_generated" in connection.calls[3][1]


def test_serialize_run_preserves_the_required_operator_action() -> None:
    timestamp = datetime(2026, 8, 28, 12, tzinfo=UTC)
    run_id = uuid4()
    source_id = uuid4()

    assert (
        serialize_run(
            {
                "id": run_id,
                "source_id": source_id,
                "thread_id": str(run_id),
                "graph_version": "3",
                "config_revision": 1,
                "status": "user_action_required",
                "current_node": "Analyzer",
                "attempt_count": 1,
                "requested_at": timestamp,
                "ready_at": timestamp,
                "started_at": timestamp,
                "finished_at": None,
                "error": "Confirm candidate volume",
                "required_action": "confirm_candidate_volume",
            }
        )["requiredAction"]
        == "confirm_candidate_volume"
    )


class PauseConnection:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []
        self.closed = False

    async def execute(self, query: str, parameters: object) -> ResultCursor:
        self.calls.append((query, parameters))
        return ResultCursor({"workflow_requested": False, "global_requested": False})

    async def close(self) -> None:
        self.closed = True


class FakePauseAsyncConnection:
    connection = PauseConnection()
    connect_kwargs: list[dict[str, object]] = []

    @classmethod
    async def connect(cls, *_args: object, **kwargs: object) -> PauseConnection:
        cls.connection = PauseConnection()
        cls.connect_kwargs.append(dict(kwargs))
        return cls.connection


@pytest.mark.asyncio
async def test_cache_queries_prefer_the_most_recently_repaired_record() -> None:
    repository = WorkflowRepository("postgresql://unused")
    connection = ScriptedConnection([None, None])

    @asynccontextmanager
    async def fake_connection() -> Any:
        yield connection

    repository._connection = cast(Any, fake_connection)
    source_id = uuid4()

    await repository.find_cached_transcript(source_id, "a" * 64)
    await repository.find_cached_artifact(source_id, "analysis_audio", "b" * 64)

    for query, _parameters in connection.calls:
        assert "ORDER BY updated_at DESC, created_at DESC, id DESC" in query


@pytest.mark.asyncio
async def test_publication_fifo_excludes_terminal_uploads() -> None:
    repository = WorkflowRepository("postgresql://unused")
    pending_id = uuid4()
    connection = ScriptedConnection([{"id": pending_id}])

    @asynccontextmanager
    async def fake_connection() -> Any:
        yield connection

    repository._connection = cast(Any, fake_connection)

    assert await repository.get_oldest_pending_upload_id() == pending_id
    query, _parameters = connection.calls[0]
    assert "status NOT IN ('published', 'user_action_required', 'failed', 'skipped')" in query


@pytest.mark.asyncio
async def test_analytics_sources_only_published_videos() -> None:
    repository = WorkflowRepository("postgresql://unused")
    upload = {
        "id": uuid4(),
        "workflow_run_id": uuid4(),
        "source_id": uuid4(),
        "youtube_video_id": "video-1",
        "published_at": datetime.now(UTC),
    }
    connection = ScriptedConnection([upload])

    @asynccontextmanager
    async def fake_connection() -> Any:
        yield connection

    repository._connection = cast(Any, fake_connection)

    assert await repository.list_published_uploads_for_analytics() == [upload]
    query = connection.calls[0][0]
    assert "yu.status = 'published'" in query
    assert "yu.youtube_video_id IS NOT NULL" in query


@pytest.mark.asyncio
async def test_analytics_snapshots_and_audit_events_share_one_transaction() -> None:
    repository = WorkflowRepository("postgresql://unused")
    connection = FakeConnection()
    retrieved_at = datetime.now(UTC)
    snapshot = {
        "id": uuid4(),
        "workflow_run_id": uuid4(),
        "source_id": uuid4(),
        "youtube_video_id": "video-1",
        "metrics": {"views": 10},
    }

    @asynccontextmanager
    async def fake_connection() -> Any:
        yield connection

    repository._connection = cast(Any, fake_connection)

    assert await repository.record_analytics_snapshots([snapshot], retrieved_at) == 1
    assert connection.transaction_entries == 1
    assert "INSERT INTO analytics_snapshots" in connection.calls[0][0]
    assert "youtube_analytics_synced" in cast(tuple[object, ...], connection.calls[1][1])


@pytest.mark.asyncio
async def test_operator_can_skip_terminal_upload_and_resume_its_run() -> None:
    repository = WorkflowRepository("postgresql://unused")
    upload_id = uuid4()
    run_id = uuid4()
    source_id = uuid4()
    candidate_id = uuid4()
    now = datetime.now(UTC)
    resumed = {
        "id": run_id,
        "source_id": source_id,
        "thread_id": f"workflow-{run_id}",
        "graph_version": "4.0.0",
        "config_revision": 1,
        "status": "runnable",
        "current_node": "publisher",
        "attempt_count": 2,
        "requested_at": now,
        "ready_at": now,
        "started_at": now,
        "finished_at": None,
        "error": None,
        "required_action": None,
    }
    connection = ScriptedConnection(
        [
            {
                "id": upload_id,
                "workflow_run_id": run_id,
                "clip_candidate_id": candidate_id,
                "source_id": source_id,
                "run_status": "user_action_required",
                "required_action": "retry",
            },
            None,
            resumed,
            None,
        ]
    )

    @asynccontextmanager
    async def fake_connection() -> Any:
        yield connection

    repository._connection = cast(Any, fake_connection)

    assert await repository.skip_youtube_upload(upload_id) == resumed
    assert "SET status = 'skipped'" in connection.calls[1][0]
    assert "SET status = 'runnable'" in connection.calls[2][0]
    assert connection.transaction_entries == 1


@pytest.mark.asyncio
async def test_source_detail_queries_are_id_scoped_and_do_not_truncate_history() -> None:
    repository = WorkflowRepository("postgresql://unused")
    source_id = uuid4()
    connection = ScriptedConnection(
        [
            {"id": source_id},
            {"id": source_id},
            {"id": uuid4(), "source_id": source_id},
        ]
    )

    @asynccontextmanager
    async def fake_connection() -> Any:
        yield connection

    repository._connection = cast(Any, fake_connection)

    await repository.get_source(source_id)
    await repository.list_source_runs(source_id)

    source_query, source_parameters = connection.calls[0]
    assert "WHERE s.id = %s" in source_query
    assert "active.status NOT IN ('completed', 'failed')" in source_query
    assert source_parameters == (source_id,)
    runs_query, runs_parameters = connection.calls[2]
    assert "WHERE source_id = %s" in runs_query
    assert "LIMIT" not in runs_query
    assert runs_parameters == (source_id,)


@pytest.mark.asyncio
async def test_collection_queries_apply_offsets_and_return_total_counts() -> None:
    repository = WorkflowRepository("postgresql://unused")
    connection = ScriptedConnection(
        [
            {"id": uuid4()},
            {"count": 73},
            {"id": uuid4()},
            {"count": 501},
        ]
    )

    @asynccontextmanager
    async def fake_connection() -> Any:
        yield connection

    repository._connection = cast(Any, fake_connection)

    await repository.list_runs(10, 40)
    assert await repository.count_runs() == 73
    await repository.list_sources(25, 200)
    assert await repository.count_sources() == 501

    assert connection.calls[0][1] == (10, 40)
    assert "LIMIT %s OFFSET %s" in connection.calls[0][0]
    assert connection.calls[2][1] == (None, None, 25, 200)
    assert "LIMIT %s OFFSET %s" in connection.calls[2][0]
    assert "WHERE s.file_available" in connection.calls[2][0]
    assert "WHERE file_available" in connection.calls[3][0]


@pytest.mark.asyncio
async def test_open_run_query_is_not_truncated_by_recent_history_limits() -> None:
    repository = WorkflowRepository("postgresql://unused")
    connection = ScriptedConnection([{"id": uuid4()}])

    @asynccontextmanager
    async def fake_connection() -> Any:
        yield connection

    repository._connection = cast(Any, fake_connection)

    await repository.list_open_runs()

    query, parameters = connection.calls[0]
    assert "status NOT IN ('completed', 'failed')" in query
    assert "LIMIT" not in query
    assert parameters is None


@pytest.mark.asyncio
async def test_selection_artifact_list_keeps_latest_response_per_chunk() -> None:
    repository = WorkflowRepository("postgresql://unused")
    connection = ScriptedConnection([None])

    @asynccontextmanager
    async def fake_connection() -> Any:
        yield connection

    repository._connection = cast(Any, fake_connection)

    await repository.list_processing_artifacts(uuid4(), "selection_response", "a" * 64)

    query = connection.calls[0][0]
    assert "DISTINCT ON ((metadata ->> 'chunkOrdinal')::integer)" in query
    assert "created_at DESC, id DESC" in query


@pytest.mark.asyncio
async def test_reviewed_render_artifacts_are_scoped_to_the_run_and_candidate() -> None:
    repository = WorkflowRepository("postgresql://unused")
    connection = ScriptedConnection([None, None])

    @asynccontextmanager
    async def fake_connection() -> Any:
        yield connection

    repository._connection = cast(Any, fake_connection)
    run_id = uuid4()
    candidate_id = uuid4()
    artifact_id = uuid4()

    await repository.find_latest_candidate_artifact(run_id, candidate_id, "preview_video")
    await repository.get_candidate_artifact(
        run_id,
        candidate_id,
        artifact_id,
        "framing_manifest",
    )

    latest_query, latest_parameters = connection.calls[0]
    assert "workflow_run_id = %s AND clip_candidate_id = %s" in latest_query
    assert "ORDER BY created_at DESC, id DESC" in latest_query
    assert latest_parameters == (run_id, candidate_id, "preview_video")
    exact_query, exact_parameters = connection.calls[1]
    assert "id = %s AND workflow_run_id = %s" in exact_query
    assert exact_parameters == (
        artifact_id,
        run_id,
        candidate_id,
        "framing_manifest",
    )


@pytest.mark.asyncio
async def test_render_candidate_joins_its_originating_transcript() -> None:
    repository = WorkflowRepository("postgresql://unused")
    connection = ScriptedConnection([None])

    @asynccontextmanager
    async def fake_connection() -> Any:
        yield connection

    repository._connection = cast(Any, fake_connection)
    run_id = uuid4()
    source_id = uuid4()

    await repository.get_render_candidate(
        run_id,
        source_id,
        73,
        0,
        approved_only=False,
    )

    query, parameters = connection.calls[0]
    assert "JOIN transcripts t ON t.id = cc.transcript_id" in query
    assert "t.workflow_run_id = wr.id" not in query
    assert parameters == (run_id, source_id, 73, 0)


@pytest.mark.asyncio
async def test_analysis_audio_is_persisted_as_an_independent_fenced_artifact() -> None:
    repository = WorkflowRepository("postgresql://unused")
    run_id = uuid4()
    source_id = uuid4()
    connection = ScriptedConnection([{"owned": True}, None, None])

    @asynccontextmanager
    async def fake_connection() -> Any:
        yield connection

    repository._connection = cast(Any, fake_connection)

    await repository.persist_analysis_audio(
        run_id=run_id,
        source_id=source_id,
        execution_fence=73,
        artifact_path="sources/source/audio.wav",
        checksum="a" * 64,
        configuration_hash="b" * 64,
        stream_index=2,
        timeline_offset_ms=1250,
        cached=False,
    )

    assert "execution_fence = %s" in connection.calls[0][0]
    assert "'analysis_audio'" in connection.calls[1][0]
    assert connection.calls[1][1][-1].obj == {
        "cached": False,
        "streamIndex": 2,
        "timelineOffsetMs": 1250,
    }
    assert connection.calls[2][1][3] == "analysis_audio_prepared"
    assert connection.calls[2][1][-1].obj == {
        "cached": False,
        "streamIndex": 2,
        "timelineOffsetMs": 1250,
    }


@pytest.mark.asyncio
async def test_durable_media_operation_claim_is_fenced_and_reconcilable() -> None:
    repository = WorkflowRepository("postgresql://unused")
    connection = ScriptedConnection(
        [
            {"found": True},
            {"operation_name": "media"},
            {"operation_name": "media"},
            {"operation_name": "media"},
        ]
    )

    assert await repository.has_active_operation(cast(Any, connection)) is True
    await repository.claim_operation("source_scan", 73, cast(Any, connection))
    await repository.clear_operation(73, cast(Any, connection))
    recovered = await repository.reconcile_abandoned_operations(cast(Any, connection))

    assert recovered == 1
    assert connection.calls[1][1] == ("source_scan", 73)
    assert connection.calls[2][1] == (73,)


@pytest.mark.asyncio
async def test_create_run_copies_its_effective_configuration() -> None:
    repository = WorkflowRepository("postgresql://unused")
    source_id = uuid4()
    connection = ScriptedConnection(
        [
            {"id": source_id},
            None,
            {"revision": 1},
            {"id": uuid4(), "source_id": source_id},
            None,
            None,
            None,
        ]
    )

    @asynccontextmanager
    async def fake_connection() -> Any:
        yield connection

    repository._connection = cast(Any, fake_connection)
    effective = {"transcription": {"model": "turbo"}}

    await repository.create_run(source_id, "2.0.0", 1, effective)

    assert "FOR UPDATE" in connection.calls[0][0]
    assert "status NOT IN ('completed', 'failed')" in connection.calls[1][0]
    insert_query, insert_parameters_value = connection.calls[3]
    insert_parameters = cast(tuple[object, ...], insert_parameters_value)
    assert "effective_configuration" in insert_query
    assert isinstance(insert_parameters[5], Jsonb)
    assert insert_parameters[5].obj == effective


@pytest.mark.asyncio
async def test_create_run_rejects_a_second_active_run_for_the_source() -> None:
    repository = WorkflowRepository("postgresql://unused")
    source_id = uuid4()
    connection = ScriptedConnection(
        [
            {"id": source_id},
            {"id": uuid4()},
        ]
    )

    @asynccontextmanager
    async def fake_connection() -> Any:
        yield connection

    repository._connection = cast(Any, fake_connection)

    with pytest.raises(InvalidWorkflowTransitionError, match="already has an active"):
        await repository.create_run(source_id, "3.0.0", 1, {})

    assert len(connection.calls) == 2


@pytest.mark.asyncio
async def test_create_run_rejects_missing_source_file_without_mutating_history() -> None:
    repository = WorkflowRepository("postgresql://unused")
    connection = ScriptedConnection([{"id": uuid4(), "file_available": False}])

    @asynccontextmanager
    async def fake_connection():
        yield connection

    repository._connection = fake_connection
    with pytest.raises(InvalidWorkflowTransitionError, match="source file is missing"):
        await repository.create_run(uuid4(), "3.0.0", 1, {})
    assert len(connection.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("hashes", [[], ["a" * 64]])
async def test_scan_reconciliation_only_hides_absent_sources(hashes) -> None:
    repository = WorkflowRepository("postgresql://unused")
    connection = ScriptedConnection([{"id": uuid4()}])

    @asynccontextmanager
    async def fake_connection():
        yield connection

    repository._connection = fake_connection
    assert await repository.reconcile_source_files(hashes) == 1
    assert connection.transaction_entries == 1
    query, params = connection.calls[0]
    assert "UPDATE sources SET file_available = false" in query
    assert "WHERE file_available AND NOT (content_hash = ANY" in query
    assert params == (hashes,)


@pytest.mark.asyncio
async def test_rediscovery_restores_existing_source_without_replacing_history() -> None:
    repository = WorkflowRepository("postgresql://unused")
    connection = ScriptedConnection([None, None])

    @asynccontextmanager
    async def fake_connection():
        yield connection

    repository._connection = fake_connection
    assert not await repository.register_discovered_source(
        content_hash="a" * 64,
        original_path="restored.mp4",
        file_size_bytes=123,
        modified_at=datetime.now(UTC),
    )
    query, params = connection.calls[1]
    assert "file_available = true" in query
    assert "WHERE content_hash = %s" in query
    assert params[0] == "restored.mp4"


@pytest.mark.asyncio
async def test_stale_execution_fence_cannot_commit_terminal_state() -> None:
    repository = WorkflowRepository("postgresql://unused")
    connection = FakeConnection()

    @asynccontextmanager
    async def fake_connection() -> Any:
        yield connection

    repository._connection = cast(Any, fake_connection)
    run = {
        "id": uuid4(),
        "source_id": uuid4(),
        "execution_fence": 73,
    }

    with pytest.raises(InvalidWorkflowTransitionError, match="no longer running"):
        await repository.mark_completed(
            run,
            current_node="publisher",
            checkpoint_id="checkpoint",
        )

    assert len(connection.calls) == 1
    query, parameters = connection.calls[0]
    assert "execution_fence = %s" in query
    assert cast(tuple[object, ...], parameters)[-1] == 73


@pytest.mark.asyncio
async def test_live_progress_is_fenced_to_the_active_execution() -> None:
    repository = WorkflowRepository("postgresql://unused")
    connection = ScriptedConnection([{"id": uuid4()}, None])

    @asynccontextmanager
    async def fake_connection() -> Any:
        yield connection

    repository._connection = cast(Any, fake_connection)
    run_id = uuid4()
    source_id = uuid4()

    await repository.update_progress(run_id, source_id, 73, "transcriber")

    query, parameters = connection.calls[0]
    assert "execution_fence = %s" in query
    assert "current_node = %s" in query
    assert parameters == ("transcriber", run_id, source_id, 73)
    event_parameters = cast(tuple[object, ...], connection.calls[1][1])
    assert event_parameters[2] == "transcriber"
    assert event_parameters[3] == "workflow_node_started"
    assert connection.transaction_entries == 1


@pytest.mark.asyncio
async def test_global_pause_handoff_preserves_a_concurrent_run_pause() -> None:
    repository = WorkflowRepository("postgresql://unused")
    run_id = uuid4()
    source_id = uuid4()
    connection = ScriptedConnection([{"status": "paused"}, None])

    await repository.mark_globally_paused(
        {
            "id": run_id,
            "source_id": source_id,
            "execution_fence": 73,
        },
        current_node="publisher",
        checkpoint_id="checkpoint",
        lock_connection=cast(Any, connection),
    )

    transition = connection.calls[0][0]
    assert "WHEN pause_requested_at IS NOT NULL THEN 'paused'" in transition
    assert "WHEN pause_requested_at IS NOT NULL THEN NULL" in transition
    assert connection.calls[1][1][3] == "workflow_paused"


@pytest.mark.asyncio
async def test_terminal_state_uses_the_lock_owning_connection() -> None:
    repository = WorkflowRepository("postgresql://unused")
    connection = ScriptedConnection([{"status": "completed"}, None, None, None])

    @asynccontextmanager
    async def unexpected_connection() -> Any:
        raise AssertionError("terminal transition opened a fresh connection")
        yield

    repository._connection = cast(Any, unexpected_connection)
    run = {
        "id": uuid4(),
        "source_id": uuid4(),
        "execution_fence": 73,
    }

    await repository.mark_completed(
        run,
        current_node="publisher",
        checkpoint_id="checkpoint",
        lock_connection=cast(Any, connection),
    )

    assert len(connection.calls) == 4
    assert "execution_fence = %s" in connection.calls[0][0]
    assert "FOR UPDATE" in connection.calls[1][0]
    source_update = connection.calls[2][0]
    assert "UPDATE sources" in source_update
    assert "run.status NOT IN ('completed', 'failed')" in source_update
    assert "THEN 'processing'::source_status" in source_update
    assert "THEN 'completed'::source_status" in source_update
    assert "THEN 'failed'::source_status" in source_update
    assert "ORDER BY run.requested_at DESC, run.id DESC" in source_update


@pytest.mark.asyncio
async def test_claim_increments_attempt_count_when_execution_starts() -> None:
    repository = WorkflowRepository("postgresql://unused")
    run_id = uuid4()
    source_id = uuid4()
    connection = ScriptedConnection(
        [
            {"id": run_id},
            {
                "id": run_id,
                "source_id": source_id,
                "graph_version": "1.0.0",
                "execution_fence": 73,
                "attempt_count": 1,
            },
            None,
        ]
    )

    claimed = await repository.claim_next_runnable(73, cast(Any, connection))

    assert claimed is not None
    update_query = connection.calls[1][0]
    assert "attempt_count = attempt_count + 1" in update_query
    assert "pending_resume_payload" in update_query


@pytest.mark.asyncio
async def test_retry_request_does_not_count_an_unclaimed_execution() -> None:
    repository = WorkflowRepository("postgresql://unused")
    run_id = uuid4()
    source_id = uuid4()
    connection = ScriptedConnection(
        [
            {
                "id": run_id,
                "source_id": source_id,
                "status": "retryable",
                "state_revision": 2,
            },
            {"id": run_id},
            None,
            None,
            None,
        ]
    )

    @asynccontextmanager
    async def fake_connection() -> Any:
        yield connection

    repository._connection = cast(Any, fake_connection)

    await repository.request_action(run_id, "retry")

    update_query = connection.calls[1][0]
    update_clause = update_query.split("RETURNING", maxsplit=1)[0]
    assert "attempt_count" not in update_clause


@pytest.mark.asyncio
async def test_permanent_failed_run_cannot_be_retried() -> None:
    repository = WorkflowRepository("postgresql://unused")
    run_id = uuid4()
    connection = ScriptedConnection(
        [
            {
                "id": run_id,
                "source_id": uuid4(),
                "status": "failed",
                "state_revision": 2,
            }
        ]
    )

    @asynccontextmanager
    async def fake_connection() -> Any:
        yield connection

    repository._connection = cast(Any, fake_connection)

    with pytest.raises(InvalidWorkflowTransitionError, match="Cannot retry"):
        await repository.request_action(run_id, "retry")

    assert len(connection.calls) == 1


@pytest.mark.asyncio
async def test_review_completion_persists_resume_payload_before_dispatch() -> None:
    repository = WorkflowRepository("postgresql://unused")
    run_id = uuid4()
    source_id = uuid4()
    connection = ScriptedConnection(
        [
            {
                "id": run_id,
                "source_id": source_id,
                "status": "waiting_for_review",
                "state_revision": 2,
            },
            {"found": False},
            {"id": run_id},
            None,
            None,
            None,
        ]
    )

    @asynccontextmanager
    async def fake_connection() -> Any:
        yield connection

    repository._connection = cast(Any, fake_connection)

    await repository.request_action(run_id, "complete_review")

    update_query = connection.calls[2][0]
    assert "pending_resume_payload" in update_query
    assert "jsonb_build_object('reviewComplete', true)" in update_query


@pytest.mark.asyncio
async def test_review_completion_rejects_unresolved_candidates() -> None:
    repository = WorkflowRepository("postgresql://unused")
    run_id = uuid4()
    connection = ScriptedConnection(
        [
            {
                "id": run_id,
                "source_id": uuid4(),
                "status": "waiting_for_review",
                "state_revision": 2,
            },
            {"found": True},
        ]
    )

    @asynccontextmanager
    async def fake_connection() -> Any:
        yield connection

    repository._connection = cast(Any, fake_connection)

    with pytest.raises(InvalidWorkflowTransitionError, match="Resolve every candidate"):
        await repository.request_action(run_id, "complete_review")

    assert len(connection.calls) == 2
    assert "review_status = 'pending'" in connection.calls[1][0]


@pytest.mark.asyncio
async def test_candidate_volume_confirmation_persists_raised_ceiling() -> None:
    repository = WorkflowRepository("postgresql://unused")
    run_id = uuid4()
    source_id = uuid4()
    connection = ScriptedConnection(
        [
            {
                "id": run_id,
                "source_id": source_id,
                "status": "user_action_required",
                "state_revision": 2,
                "required_action": "confirm_candidate_volume",
            },
            {"id": run_id},
            None,
            None,
            None,
        ]
    )

    @asynccontextmanager
    async def fake_connection() -> Any:
        yield connection

    repository._connection = cast(Any, fake_connection)

    await repository.request_action(
        run_id,
        "confirm_candidate_volume",
        candidate_hard_ceiling=250,
    )

    update_query, parameters = connection.calls[1]
    assert "pending_resume_payload = %s::jsonb" in update_query
    payload = cast(tuple[object, ...], parameters)[0]
    assert isinstance(payload, Jsonb)
    assert payload.obj == {
        "candidateVolumeConfirmed": True,
        "candidateHardCeiling": 250,
    }


@pytest.mark.asyncio
async def test_user_action_rejects_a_different_operator_command() -> None:
    repository = WorkflowRepository("postgresql://unused")
    run_id = uuid4()
    connection = ScriptedConnection(
        [
            {
                "id": run_id,
                "source_id": uuid4(),
                "status": "user_action_required",
                "state_revision": 2,
                "required_action": "retry",
            }
        ]
    )

    @asynccontextmanager
    async def fake_connection() -> Any:
        yield connection

    repository._connection = cast(Any, fake_connection)

    with pytest.raises(InvalidWorkflowTransitionError, match="Cannot confirm_candidate_volume"):
        await repository.request_action(run_id, "confirm_candidate_volume")

    assert len(connection.calls) == 1


@pytest.mark.asyncio
async def test_pause_monitor_reuses_one_autocommit_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakePauseAsyncConnection.connect_kwargs = []
    monkeypatch.setattr(repository_module, "AsyncConnection", FakePauseAsyncConnection)
    repository = WorkflowRepository("postgresql://unused")
    run_id = uuid4()

    async with repository.pause_request_monitor(run_id, 73) as monitor:
        assert await monitor.is_requested() is False
        assert await monitor.is_requested() is False

    assert len(FakePauseAsyncConnection.connect_kwargs) == 1
    assert FakePauseAsyncConnection.connect_kwargs[0]["autocommit"] is True
    assert len(FakePauseAsyncConnection.connection.calls) == 2
    assert FakePauseAsyncConnection.connection.closed


@pytest.mark.asyncio
async def test_availability_leases_are_durable_batched_and_independent_of_completed_run():
    upload = {"id": uuid4(), "youtube_video_id": "video-1"}
    connection = ScriptedConnection([upload])
    repository = WorkflowRepository("postgresql://unused")

    @asynccontextmanager
    async def connect():
        yield connection

    repository._connection = connect
    assert await repository.claim_availability_checks() == [upload]
    query, params = connection.calls[0]
    assert "FOR UPDATE SKIP LOCKED" in query
    assert "LIMIT 50" in query
    assert "interval '5 minutes'" in query
    assert "status = 'published'" in query
    assert "workflow_runs" not in query
    assert params[:2] == (None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("saved", [True, False])
async def test_availability_save_requires_current_lease_and_video_without_touching_upload(saved):
    upload = {"id": uuid4(), "youtube_video_id": "video-1", "availability_check_token": uuid4()}
    connection = ScriptedConnection([{"id": upload["id"]} if saved else None])
    repository = WorkflowRepository("postgresql://unused")

    @asynccontextmanager
    async def connect():
        yield connection

    repository._connection = connect
    assert (
        await repository.save_viewing_availability(upload, {"status": "restricted"}, 120) is saved
    )
    query, params = connection.calls[0]
    assert "AND youtube_video_id = %s AND availability_check_token = %s" in query
    assert "SET status" not in query
    assert "updated_at" not in query
    assert params[2:] == (upload["id"], "video-1", upload["availability_check_token"])
