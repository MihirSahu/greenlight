"""Opt-in regression: session-local clones, synthetic data, always rolled back."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from psycopg import AsyncConnection, sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from greenlight_workflow.config import Settings
from greenlight_workflow.individual_publications import PublicationRepository
from greenlight_workflow.repository import InvalidWorkflowTransitionError, WorkflowRepository


@pytest.mark.asyncio
async def test_cross_source_approval_order_leases_and_clip_actions():
    url = os.environ.get("GREENLIGHT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("GREENLIGHT_TEST_DATABASE_URL is required")
    connection = await AsyncConnection.connect(url, row_factory=dict_row)
    try:
        tables = [
            "sources",
            "workflow_runs",
            "clip_candidates",
            "artifacts",
            "youtube_uploads",
            "workflow_events",
            "workflow_operation_claims",
        ]
        for name in tables:
            await connection.execute(
                sql.SQL(
                    "CREATE TEMP TABLE {} (LIKE public.{} INCLUDING DEFAULTS "
                    "INCLUDING CONSTRAINTS INCLUDING INDEXES)"
                ).format(sql.Identifier(name), sql.Identifier(name))
            )
            row = await (
                await connection.execute(
                    "SELECT relnamespace = pg_my_temp_schema() AS temporary "
                    "FROM pg_class WHERE oid=to_regclass(%s)",
                    (name,),
                )
            ).fetchone()
            assert row and row["temporary"]
        await connection.execute("CREATE TEMP SEQUENCE publication_test_event_id")
        await connection.execute(
            "ALTER TABLE workflow_events ALTER COLUMN id SET DEFAULT "
            "nextval('pg_temp.publication_test_event_id')"
        )
        repository = WorkflowRepository(url)

        @asynccontextmanager
        async def owned_connection():
            yield connection

        repository._connection = owned_connection
        run_a, run_b, source_a, source_b = [uuid4() for _ in range(4)]
        for run, source in [(run_a, source_a), (run_b, source_b)]:
            await connection.execute(
                "INSERT INTO sources (id,content_hash,original_path,file_size_bytes,"
                "modified_at,ownership_acknowledged_at) "
                "VALUES (%s,%s,'synthetic.mp4',10,now(),now())",
                (source, source.hex * 2),
            )
            await connection.execute(
                "INSERT INTO workflow_runs (id,source_id,thread_id,graph_version,config_revision,"
                "status,current_node) "
                "VALUES (%s,%s,%s,'5.0.0',1,'waiting_for_review','finalizer')",
                (run, source, str(run)),
            )
        approvals = []
        pending = uuid4()
        for ordinal, (run, source) in enumerate(
            [(run_a, source_a), (run_b, source_b), (run_a, source_a), (run_a, source_a)]
        ):
            candidate, preview = (pending if ordinal == 3 else uuid4()), uuid4()
            await connection.execute(
                "INSERT INTO clip_candidates (id,workflow_run_id,source_id,transcript_id,ordinal,"
                "start_word_index,"
                "end_word_index,start_ms,end_ms,transcript_excerpt,selection_reason,hook,review_status,"
                "approved_preview_artifact_id,approved_preview_checksum,publication_authorized_at) "
                "VALUES (%s,%s,%s,%s,%s,0,1,0,1000,'Synthetic text','test','test',%s,%s,%s,now())",
                (
                    candidate,
                    run,
                    source,
                    uuid4(),
                    ordinal,
                    "pending" if ordinal == 3 else "approved",
                    None if ordinal == 3 else preview,
                    None if ordinal == 3 else "a" * 64,
                ),
            )
            if ordinal == 3:
                continue
            upload = uuid4()
            await connection.execute(
                "INSERT INTO youtube_uploads (id,workflow_run_id,clip_candidate_id,status,ready_at,"
                "created_at,idempotency_key) "
                "VALUES (%s,%s,%s,'awaiting_final_render',now(),%s,%s)",
                (
                    upload,
                    run,
                    candidate,
                    datetime.now(UTC) + timedelta(seconds=ordinal),
                    upload.hex,
                ),
            )
            approvals.append(upload)

        # Closing source review must not make queued render dependencies eligible
        # for retention, including another artifact row sharing the same bytes.
        historical_run = uuid4()
        await connection.execute(
            "INSERT INTO workflow_runs "
            "(id,source_id,thread_id,graph_version,config_revision,status) "
            "VALUES (%s,%s,%s,'5.0.0',1,'completed')",
            (historical_run, source_a, str(historical_run)),
        )
        await connection.execute(
            "UPDATE workflow_runs SET status='completed' WHERE id=%s", (run_a,)
        )
        dependency, shared_dependency, unrelated = [uuid4() for _ in range(3)]
        for artifact_id, run, path in [
            (dependency, run_a, "synthetic/shared.ass"),
            (shared_dependency, historical_run, "synthetic/shared.ass"),
            (unrelated, historical_run, "synthetic/unrelated.ass"),
        ]:
            await connection.execute(
                "INSERT INTO artifacts (id,workflow_run_id,source_id,artifact_type,path,checksum,"
                "producing_stage,configuration_hash,created_at) "
                "VALUES (%s,%s,%s,'captions_ass',%s,%s,'previewer',%s,now()-interval '40 days')",
                (artifact_id, run, source_a, path, "b" * 64, "b" * 64),
            )
        eligible = await repository.list_artifact_cleanup_candidates(30, 100, connection)
        assert {row["id"] for row in eligible} == {unrelated}
        await connection.execute(
            "UPDATE youtube_uploads SET status='skipped' WHERE workflow_run_id=%s", (run_a,)
        )
        eligible = await repository.list_artifact_cleanup_candidates(30, 100, connection)
        assert {row["id"] for row in eligible} == {dependency, shared_dependency, unrelated}
        await connection.execute(
            "UPDATE youtube_uploads SET status='awaiting_final_render' WHERE workflow_run_id=%s",
            (run_a,),
        )
        await connection.execute(
            "UPDATE workflow_runs SET status='waiting_for_review' WHERE id=%s", (run_a,)
        )

        first = await repository.claim_individual_publication(10, connection)
        assert first and first["id"] == approvals[0]
        await repository.claim_operation("individual_publication", 10, connection)
        scoped = PublicationRepository(Settings(database_url=url), first)
        scoped._connection = owned_connection
        # Registration fills the existing queue item; it cannot duplicate it.
        artifact = await scoped.persist_processing_artifact(
            run_id=run_a,
            source_id=source_a,
            execution_fence=10,
            clip_candidate_id=first["clip_candidate_id"],
            artifact_type="final_video",
            artifact_path="synthetic/final.mp4",
            checksum="a" * 64,
            configuration_hash="a" * 64,
            producing_stage="finalizer",
            metadata={},
            event_type="final_render_completed",
        )
        row = await (
            await connection.execute(
                "SELECT status,final_artifact_id FROM youtube_uploads WHERE id=%s", (first["id"],)
            )
        ).fetchone()
        assert row == {"status": "ready", "final_artifact_id": artifact}
        # A prior recoverable failure can leave an older resumeStatus behind.
        # An unexpected error must resume the latest durable phase, not reupload.
        await connection.execute(
            "UPDATE youtube_uploads SET status='ready_to_publish', "
            "response_metadata=%s::jsonb WHERE id=%s",
            (Jsonb({"resumeStatus": "ready"}), first["id"]),
        )
        await repository.finish_individual_publication_step(
            first, status="user_action_required", error="Unexpected interruption"
        )
        row = await (
            await connection.execute(
                "SELECT response_metadata->>'resumeStatus' AS phase "
                "FROM youtube_uploads WHERE id=%s",
                (first["id"],),
            )
        ).fetchone()
        assert row and row["phase"] == "ready_to_publish"
        await repository.retry_youtube_upload(first["id"])
        first = await repository.claim_individual_publication(10, connection)
        assert first and first["id"] == approvals[0]
        await repository.finish_individual_publication_step(first)
        await repository.clear_operation(10, connection)
        await connection.execute(
            "UPDATE youtube_uploads SET status='published' WHERE id=%s", (first["id"],)
        )

        second = await repository.claim_individual_publication(20, connection)
        assert second and second["id"] == approvals[1]  # B precedes A's second approval.
        await repository.claim_operation("individual_publication", 20, connection)
        # Simulate restart/handoff: stale writers cannot use the new lease.
        await repository.clear_operation(20, connection)
        recovered = await repository.claim_individual_publication(30, connection)
        assert recovered and recovered["id"] == second["id"]
        await repository.claim_operation("individual_publication", 30, connection)
        stale = PublicationRepository(Settings(database_url=url), second)
        with pytest.raises(InvalidWorkflowTransitionError):
            await stale._assert_execution_fence(connection, run_b, source_b, 20)
        await repository.finish_individual_publication_step(
            recovered, status="retryable", delay=300, error="temporary"
        )
        await repository.clear_operation(30, connection)
        assert (
            await repository.claim_individual_publication(40, connection) is None
        )  # Backoff preserves order.
        await connection.execute(
            "UPDATE youtube_uploads SET status='user_action_required' WHERE id=%s", (second["id"],)
        )
        assert (await repository.retry_youtube_upload(second["id"]))[
            "status"
        ] == "waiting_for_review"
        await connection.execute(
            "UPDATE youtube_uploads SET status='user_action_required' WHERE id=%s", (second["id"],)
        )
        assert (await repository.skip_youtube_upload(second["id"]))[
            "status"
        ] == "waiting_for_review"
        third = await repository.claim_individual_publication(40, connection)
        assert third and third["id"] == approvals[2]
        row = await (
            await connection.execute(
                "SELECT review_status FROM clip_candidates WHERE id=%s", (pending,)
            )
        ).fetchone()
        assert row and row["review_status"] == "pending"
    finally:
        await connection.rollback()
        await connection.close()
