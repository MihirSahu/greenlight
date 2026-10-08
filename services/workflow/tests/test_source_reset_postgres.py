"""Opt-in PostgreSQL regression using only temporary tables and synthetic media.

Set GREENLIGHT_TEST_DATABASE_URL to a migrated database. All domain names are
shadowed by session-local tables, FK constraints point only to those tables,
and the outer transaction is always rolled back. No project records are used.
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from psycopg import AsyncConnection, sql
from psycopg.rows import dict_row

from greenlight_workflow.config import Settings
from greenlight_workflow.repository import InvalidWorkflowTransitionError, WorkflowRepository
from greenlight_workflow.source_reset import SourceResetService


@pytest.mark.asyncio
async def test_cleanup_preserves_publications_analytics_and_allows_regeneration(tmp_path):
    database_url = os.environ.get("GREENLIGHT_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("GREENLIGHT_TEST_DATABASE_URL is required for temporary-table regression")
    connection = await AsyncConnection.connect(database_url, row_factory=dict_row)
    try:
        tables = (
            "sources",
            "configuration_snapshots",
            "workflow_runs",
            "transcripts",
            "clip_candidates",
            "artifacts",
            "workflow_events",
            "youtube_uploads",
            "analytics_snapshots",
        )
        for table in tables:
            await connection.execute(
                sql.SQL(
                    "CREATE TEMP TABLE {} (LIKE public.{} INCLUDING DEFAULTS "
                    "INCLUDING CONSTRAINTS INCLUDING INDEXES)"
                ).format(sql.Identifier(table), sql.Identifier(table))
            )
        # LIKE copies bigserial defaults that point at public sequences; replace them.
        for table in ("workflow_events", "analytics_snapshots"):
            sequence = f"cleanup_test_{table}_id_seq"
            await connection.execute(
                sql.SQL("CREATE TEMP SEQUENCE {}").format(sql.Identifier(sequence))
            )
            await connection.execute(
                sql.SQL("ALTER TABLE {} ALTER COLUMN id SET DEFAULT nextval({}::regclass)").format(
                    sql.Identifier(table), sql.Literal(f"pg_temp.{sequence}")
                )
            )
        # Fail safely if any domain name resolves outside this session's temporary schema.
        for table in tables:
            row = await (
                await connection.execute(
                    "SELECT relnamespace = pg_my_temp_schema() AS temporary "
                    "FROM pg_class WHERE oid = to_regclass(%s)",
                    (table,),
                )
            ).fetchone()
            assert row and row["temporary"]
        for table, column, parent in (
            ("workflow_runs", "source_id", "sources"),
            ("transcripts", "workflow_run_id", "workflow_runs"),
            ("clip_candidates", "workflow_run_id", "workflow_runs"),
            ("clip_candidates", "transcript_id", "transcripts"),
            ("artifacts", "workflow_run_id", "workflow_runs"),
            ("artifacts", "clip_candidate_id", "clip_candidates"),
            ("workflow_events", "workflow_run_id", "workflow_runs"),
            ("workflow_events", "clip_candidate_id", "clip_candidates"),
            ("youtube_uploads", "workflow_run_id", "workflow_runs"),
            ("youtube_uploads", "clip_candidate_id", "clip_candidates"),
            ("youtube_uploads", "final_artifact_id", "artifacts"),
            ("analytics_snapshots", "youtube_upload_id", "youtube_uploads"),
        ):
            await connection.execute(
                sql.SQL("ALTER TABLE {} ADD FOREIGN KEY ({}) REFERENCES {} (id)").format(
                    sql.Identifier(table), sql.Identifier(column), sql.Identifier(parent)
                )
            )
        for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
            await connection.execute(
                sql.SQL("CREATE TEMP TABLE {} (thread_id text)").format(sql.Identifier(table))
            )
        await connection.execute("INSERT INTO configuration_snapshots (revision) VALUES (1)")
        source, other_source = uuid4(), uuid4()
        for sid in (source, other_source):
            await connection.execute(
                "INSERT INTO sources (id, content_hash, original_path, file_size_bytes, "
                "modified_at, ownership_acknowledged_at) VALUES (%s, %s, %s, 100, now(), now())",
                (sid, sid.hex * 2, f"{sid}.mp4"),
            )
        run, unpublished_run, other_run = uuid4(), uuid4(), uuid4()
        for rid, sid in ((run, source), (unpublished_run, source), (other_run, other_source)):
            await connection.execute(
                "INSERT INTO workflow_runs (id, source_id, thread_id, graph_version, "
                "config_revision, status) VALUES (%s, %s, %s, '4.0.0', 1, 'waiting_for_review')",
                (rid, sid, str(rid)),
            )
            for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
                await connection.execute(
                    sql.SQL("INSERT INTO {} VALUES (%s)").format(sql.Identifier(table)), (str(rid),)
                )
        published_clip, pending_clip, rejected_clip, never_uploaded, other_clip = (
            uuid4() for _ in range(5)
        )
        settings = Settings(work_root=tmp_path / "work", source_root=tmp_path / "sources")
        source_file = settings.source_root / "video.mp4"
        source_file.parent.mkdir(parents=True)
        source_file.write_bytes(b"original")
        for ordinal, (cid, rid, sid) in enumerate(
            (
                (published_clip, run, source),
                (pending_clip, run, source),
                (rejected_clip, run, source),
                (never_uploaded, unpublished_run, source),
                (other_clip, other_run, other_source),
            )
        ):
            tid, preview, final = uuid4(), uuid4(), uuid4()
            await connection.execute(
                "INSERT INTO transcripts (id, workflow_run_id, source_id, provider, model, "
                "configuration_hash, artifact_path, checksum) "
                "VALUES (%s, %s, %s, 'test', 'test', %s, 'transcript.json', %s)",
                (tid, rid, sid, cid.hex * 2, "a" * 64),
            )
            await connection.execute(
                "INSERT INTO clip_candidates (id, workflow_run_id, source_id, transcript_id, "
                "ordinal, start_word_index, end_word_index, start_ms, end_ms, "
                "transcript_excerpt, selection_reason, hook, review_status, "
                "approved_preview_artifact_id, approved_preview_checksum, publication_metadata) "
                "VALUES (%s, %s, %s, %s, %s, 0, 2, 0, 1000, 'Hello world', 'test scene', "
                "'scene title', 'approved', %s, %s, "
                '\'{"title":"English title","description":"Scene description",'
                '"tags":["test"]}\')',
                (cid, rid, sid, tid, ordinal, preview, "a" * 64),
            )
            for aid, kind in ((preview, "preview_video"), (final, "final_video")):
                path = settings.work_root / "clips" / str(cid) / f"{kind}.mp4"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"synthetic clip")
                await connection.execute(
                    "INSERT INTO artifacts (id, workflow_run_id, source_id, clip_candidate_id, "
                    "artifact_type, path, checksum, producing_stage, configuration_hash) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, 'test', %s)",
                    (aid, rid, sid, cid, kind, str(path), "a" * 64, "a" * 64),
                )
            await connection.execute(
                "INSERT INTO workflow_events (workflow_run_id, source_id, clip_candidate_id, "
                "event_type) VALUES (%s, %s, %s, 'test')",
                (rid, sid, cid),
            )
            if cid in (published_clip, pending_clip, other_clip):
                upload = uuid4()
                await connection.execute(
                    "INSERT INTO youtube_uploads (id, workflow_run_id, clip_candidate_id, "
                    "final_artifact_id, status, youtube_video_id, idempotency_key, published_at) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, CASE WHEN %s THEN now() END)",
                    (
                        upload,
                        rid,
                        cid,
                        final,
                        "private_processing" if cid == pending_clip else "published",
                        str(cid),
                        str(upload),
                        cid != pending_clip,
                    ),
                )
                # Explicit IDs avoid advancing the production bigserial sequence.
                await connection.execute(
                    "INSERT INTO analytics_snapshots (youtube_upload_id, metrics) "
                    "VALUES (%s, '{\"views\":42}')",
                    (upload,),
                )

        async def records(table):
            return await (
                await connection.execute(
                    sql.SQL("SELECT * FROM {} ORDER BY id").format(sql.Identifier(table))
                )
            ).fetchall()

        snapshots_before = await records("analytics_snapshots")
        publications_before = await records("youtube_uploads")
        metadata_before = await (
            await connection.execute(
                "SELECT publication_metadata FROM clip_candidates WHERE id = %s",
                (published_clip,),
            )
        ).fetchone()
        repository = WorkflowRepository("unused")

        @asynccontextmanager
        async def temporary_connection():
            yield connection

        repository._connection = temporary_connection
        # Use a distinct advisory key so this isolated regression cannot block the real worker.
        settings.workflow_advisory_lock_key = 900_000_000 + os.getpid()
        settings.langgraph_schema = "pg_temp"
        service = SourceResetService(settings, repository)
        result = await service.delete_clips(source)
        assert result["deletedClips"] == 4 and result["deletedRuns"] == 1
        assert result["warning"] is None
        assert await records("analytics_snapshots") == snapshots_before
        publications_after = await records("youtube_uploads")
        for before, after in zip(publications_before, publications_after, strict=True):
            if before["clip_candidate_id"] == pending_clip:
                assert after["status"] == "skipped"
                assert after["youtube_video_id"] == before["youtube_video_id"]
                assert "pending publication stopped" in after["error"]
            else:
                assert after == before
        assert (
            await (
                await connection.execute(
                    "SELECT publication_metadata FROM clip_candidates WHERE id = %s",
                    (published_clip,),
                )
            ).fetchone()
            == metadata_before
        )
        assert {row["id"] for row in await records("clip_candidates")} == {
            published_clip,
            pending_clip,
            other_clip,
        }
        for cid in (published_clip, pending_clip, rejected_clip, never_uploaded):
            assert not (settings.work_root / "clips" / str(cid)).exists()
        assert (settings.work_root / "clips" / str(other_clip)).is_dir()
        assert source_file.read_bytes() == b"original"
        assert not any(
            row["retained"] for row in await records("artifacts") if row["workflow_run_id"] == run
        )
        archived = await repository.get_run(run)
        assert archived["status"] == "completed" and archived["current_node"] == "clips_deleted"
        with pytest.raises(InvalidWorkflowTransitionError):
            await repository.request_action(run, "retry")
        assert (await service.delete_clips(source))["deletedClips"] == 0
        assert await records("analytics_snapshots") == snapshots_before
        analytics_uploads = await repository.list_published_uploads_for_analytics()
        assert {row["youtube_video_id"] for row in analytics_uploads} == {
            str(published_clip),
            str(other_clip),
        }
        assert (
            await repository.record_analytics_snapshots(
                [{**row, "metrics": {"views": 84}} for row in analytics_uploads], datetime.now(UTC)
            )
            == 2
        )
        assert len(await records("analytics_snapshots")) == len(snapshots_before) + 2
        # Exercise the actual active-run guard: archived history must not prevent Start.
        new_run = await repository.create_run(source, "4.0.0", 1, {})
        assert new_run["status"] == "runnable"
        for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
            rows = await (
                await connection.execute(sql.SQL("SELECT * FROM {}").format(sql.Identifier(table)))
            ).fetchall()
            assert rows == [{"thread_id": str(other_run)}]
    finally:
        await connection.rollback()
        await connection.close()
