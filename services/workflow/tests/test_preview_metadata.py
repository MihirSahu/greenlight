from __future__ import annotations

import json
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from greenlight_workflow.config import Settings
from greenlight_workflow.graph.state import WorkflowState
from greenlight_workflow.graph.version_3 import route_after_previewer
from greenlight_workflow.rendering import RenderingService
from greenlight_workflow.repository import InvalidWorkflowTransitionError
from greenlight_workflow.scene_metadata import SceneMetadataError, SceneMetadataService
from greenlight_workflow.selection import _render_config
from greenlight_workflow.workflow_errors import (
    WorkflowDeferredError,
    WorkflowUserActionRequiredError,
)

RESULT = {
    "title": "The presenter accepts a new responsibility",
    "description": "The director asks the presenter to run the new demo.",
    "tags": ["training", "responsibility"],
}


def candidate() -> dict[str, Any]:
    return {
        "id": uuid4(),
        "original_path": "Product.Demo.Day.2026.1080p.mp4",
        "transcript_excerpt": "新人の研修を担当してください",
        "publication_metadata": {},
        "render_configuration": _render_config(
            {"metadataPolicyVersion": 1, "metadataModel": "frozen-model"}, Settings()
        ),
    }


def setup_service(tmp_path, monkeypatch, candidates):
    config = Settings(
        work_root=tmp_path / "work",
        source_root=tmp_path / "sources",
        openai_api_key=SecretStr("test-only"),
        metadata_model="changed-model",
    )
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "output": [{"content": [{"type": "output_text", "text": json.dumps(RESULT)}]}],
            },
        )

    metadata = SceneMetadataService(config, transport=httpx.MockTransport(respond))
    repository = AsyncMock()
    repository.count_render_candidates.return_value = len(candidates)
    repository.get_render_candidate.side_effect = lambda *args, **kwargs: candidates[args[3]]
    service = RenderingService(config, cast(Any, repository), scene_metadata=metadata)
    render = AsyncMock()
    monkeypatch.setattr(service, "_render_candidate", render)
    state: WorkflowState = {
        "workflow_run_id": str(uuid4()),
        "source_id": str(uuid4()),
        "preview_candidate_count": len(candidates),
    }
    return service, repository, metadata, state, requests, render


async def test_entire_queue_has_english_metadata_before_review(tmp_path, monkeypatch):
    candidates = [candidate(), candidate()]
    candidates[1]["transcript_excerpt"] = "部長は責任を受け入れる"
    service, repository, _, state, requests, render = setup_service(
        tmp_path, monkeypatch, candidates
    )
    saved = []

    async def persist(**kwargs):
        saved.append(kwargs)
        assert render.await_count == len(saved)
        assert route_after_previewer(state) != "finalizer"

    repository.persist_generated_metadata.side_effect = persist
    state.update(await service.render_preview(state, 73))
    assert route_after_previewer(state) == "previewer"
    state.update(await service.render_preview(state, 73))
    assert route_after_previewer(state) == "finalizer"
    assert len(saved) == 2
    assert all(item["metadata"] == RESULT and item["execution_fence"] == 73 for item in saved)
    assert all(payload["model"] == "frozen-model" for payload in requests)
    reference = json.loads(requests[0]["input"][1]["content"])
    assert reference == {
        "videoName": "Product Demo Day (2026)",
        "subtitles": candidates[0]["transcript_excerpt"],
    }


@pytest.mark.parametrize("mode", ["legacy", "saved", "final"])
async def test_legacy_saved_and_final_candidates_do_not_generate(tmp_path, monkeypatch, mode):
    item = candidate()
    if mode == "legacy":
        item["render_configuration"] = _render_config({}, Settings())
    if mode == "saved":
        item["publication_metadata"] = {"title": "Operator edit"}
    service, repository, _, state, requests, _ = setup_service(tmp_path, monkeypatch, [item])
    if mode == "final":
        assert (await service.render_final(state, 73))["approved_clip_cursor"] == 1
    else:
        assert (await service.render_preview(state, 73))["preview_candidate_cursor"] == 1
    assert not requests
    repository.persist_generated_metadata.assert_not_awaited()


@pytest.mark.parametrize("requires_action", [False, True])
async def test_provider_failure_does_not_advance_preview_cursor(
    tmp_path, monkeypatch, requires_action
):
    service, repository, metadata, state, _, _ = setup_service(tmp_path, monkeypatch, [candidate()])
    monkeypatch.setattr(
        metadata,
        "generate",
        AsyncMock(
            side_effect=SceneMetadataError(
                "Generation failed", requires_user_action=requires_action
            )
        ),
    )
    expected = WorkflowUserActionRequiredError if requires_action else WorkflowDeferredError
    with pytest.raises(expected, match="Generation failed"):
        await service.render_preview(state, 73)
    repository.persist_generated_metadata.assert_not_awaited()
    assert state.get("preview_candidate_cursor", 0) == 0


async def test_retry_reuses_cache_after_persistence_failure(tmp_path, monkeypatch):
    service, repository, _, state, requests, render = setup_service(
        tmp_path, monkeypatch, [candidate()]
    )
    repository.persist_generated_metadata.side_effect = [
        InvalidWorkflowTransitionError("lost fence"),
        None,
    ]
    with pytest.raises(InvalidWorkflowTransitionError):
        await service.render_preview(state, 73)
    assert (await service.render_preview(state, 74))["preview_candidate_cursor"] == 1
    assert len(requests) == 1
    assert render.await_count == 2
    assert repository.persist_generated_metadata.await_args.kwargs["execution_fence"] == 74


async def test_banner_preview_waits_for_durable_metadata(tmp_path, monkeypatch):
    item = candidate()
    item["render_configuration"].update(
        brandingPolicyVersion=1, titleBannerEnabled=True, cherbiWatermarkEnabled=False
    )
    renderer, repository, _, state, _, render = setup_service(tmp_path, monkeypatch, [item])

    async def persist(**kwargs):
        render.assert_not_awaited()
        assert kwargs["metadata"] == RESULT

    repository.persist_generated_metadata.side_effect = persist
    await renderer.render_preview(state, 73)
    assert render.await_args.kwargs["candidate"]["publication_metadata"] == RESULT
    assert item["publication_metadata"] == {}  # Do not mutate the retrieved row.
