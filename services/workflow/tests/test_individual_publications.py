from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any, cast
from uuid import uuid4

import pytest

import greenlight_workflow.individual_publications as module
from greenlight_workflow.config import Settings
from greenlight_workflow.repository import InvalidWorkflowTransitionError


def upload(final=None):
    return {
        "id": uuid4(),
        "workflow_run_id": uuid4(),
        "source_id": uuid4(),
        "clip_candidate_id": uuid4(),
        "execution_fence": 77,
        "final_artifact_id": final,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("final", [None, "final-artifact"])
async def test_each_step_only_renders_or_publishes_its_selected_clip(monkeypatch, final):
    job, calls = upload(final), []

    class Renderer:
        def __init__(self, settings, repository):
            assert repository.upload == job

        async def render_final(self, state, fence):
            calls.append(("render", state, fence))

    class Publisher:
        def __init__(self, settings, repository, youtube):
            assert repository.upload == job

        async def publish_next(self, state, fence):
            calls.append(("publish", state, fence))

    async def paused():
        return False

    monkeypatch.setattr(module, "RenderingService", Renderer)
    monkeypatch.setattr(module, "PublishingService", Publisher)
    await module.process_individual_publication(Settings(), job, cast(Any, object()), paused)
    assert len(calls) == 1
    assert calls[0][0] == ("render" if final is None else "publish")
    assert calls[0][1]["workflow_run_id"] == str(job["workflow_run_id"])
    assert calls[0][2] == 77


@pytest.mark.asyncio
async def test_global_pause_cancels_media_and_waits_for_cleanup(monkeypatch):
    cleaned = asyncio.Event()

    class Renderer:
        def __init__(self, *args):
            pass

        async def render_final(self, *args):
            try:
                await asyncio.Event().wait()
            finally:
                cleaned.set()

    async def paused():
        return True

    monkeypatch.setattr(module, "RenderingService", Renderer)
    await module.process_individual_publication(Settings(), upload(), cast(Any, object()), paused)
    assert cleaned.is_set()


@pytest.mark.asyncio
async def test_repository_fences_artifact_writes_to_the_selected_clip():
    repository = module.PublicationRepository(Settings(), upload())
    with pytest.raises(InvalidWorkflowTransitionError, match="does not belong"):
        await repository.persist_processing_artifact(clip_candidate_id=uuid4())


@pytest.mark.asyncio
async def test_repository_rejects_missing_or_stale_publication_lease():
    class Connection:
        async def execute(self, query, params):
            assert "oc.execution_fence" in query
            assert "yu.execution_fence" in query
            assert "cc.review_status = 'approved'" in query
            return self

        async def fetchone(self):
            return None

    repository = module.PublicationRepository(Settings(), upload())
    with pytest.raises(InvalidWorkflowTransitionError, match="lease was lost"):
        await repository._assert_execution_fence(cast(Any, Connection()), uuid4(), uuid4(), 77)


@pytest.mark.asyncio
async def test_render_candidate_cannot_escape_its_single_clip(monkeypatch):
    job = upload()
    repository = module.PublicationRepository(Settings(), job)

    @asynccontextmanager
    async def connection():
        yield object()

    async def lease(*args):
        pass

    async def candidate(source_id, candidate_id):
        assert candidate_id == job["clip_candidate_id"]
        return {"id": candidate_id}

    monkeypatch.setattr(repository, "_connection", connection)
    monkeypatch.setattr(repository, "_assert_execution_fence", lease)
    monkeypatch.setattr(repository, "get_sample_candidate", candidate)
    args = job["workflow_run_id"], job["source_id"], 77
    assert await repository.count_render_candidates(*args, approved_only=True) == 1
    assert await repository.get_render_candidate(*args, 0, approved_only=True) == {
        "id": job["clip_candidate_id"]
    }
    assert await repository.get_render_candidate(*args, 1, approved_only=True) is None
    with pytest.raises(InvalidWorkflowTransitionError):
        await repository.count_render_candidates(*args, approved_only=False)
