"""Frozen Phase 3 graph contract: selection, previews, captions, and final renders."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import interrupt

from ..workflow_errors import WorkflowUserActionRequiredError
from .context import WorkflowContext
from .state import WorkflowState


def _entered(node: str) -> WorkflowState:
    return {"current_node": node, "phase_trace": [node]}


def _context(runtime: Runtime[WorkflowContext]) -> tuple[WorkflowContext, int]:
    if runtime.context is None or runtime.context.execution_fence is None:
        raise RuntimeError("Workflow runtime context is missing an execution fence")
    return runtime.context, runtime.context.execution_fence


async def prober(
    state: WorkflowState,
    runtime: Runtime[WorkflowContext],
) -> WorkflowState:
    if runtime.context is None or runtime.context.ingestion is None:
        return _entered("prober")
    context, fence = _context(runtime)
    assert context.ingestion is not None
    result = await context.ingestion.probe(state, fence)
    return {**_entered("prober"), **result}


async def transcriber(
    state: WorkflowState,
    runtime: Runtime[WorkflowContext],
) -> WorkflowState:
    if runtime.context is None or runtime.context.ingestion is None:
        return _entered("transcriber")
    context, fence = _context(runtime)
    assert context.ingestion is not None
    transcribed = await context.ingestion.transcribe(state, fence)
    merged: WorkflowState = {**state, **transcribed}
    if context.analysis is None:
        return {**_entered("transcriber"), **transcribed}
    chunked = await context.analysis.prepare_chunks(merged, fence)
    return {**_entered("transcriber"), **transcribed, **chunked}


async def analyzer(
    state: WorkflowState,
    runtime: Runtime[WorkflowContext],
) -> WorkflowState:
    cursor = state.get("transcript_chunk_cursor", 0)
    count = state.get("transcript_chunk_count", 0)
    if runtime.context is None or runtime.context.analysis is None:
        return {
            **_entered("analyzer"),
            "transcript_chunk_cursor": min(cursor + 1, count),
            "selection_finalized": cursor + 1 >= count,
        }
    context, fence = _context(runtime)
    assert context.analysis is not None
    if cursor < count:
        result = await context.analysis.analyze_chunk(state, fence)
        return {**_entered("analyzer"), **result}
    if not state.get("selection_finalized", False):
        result = await context.analysis.finalize_candidates(state, fence)
        return {**_entered("analyzer"), **result}
    guard = context.analysis.volume_guard(state)
    if guard is not None:
        resume = interrupt(guard)
        if not isinstance(resume, Mapping) or resume.get("candidateVolumeConfirmed") is not True:
            raise WorkflowUserActionRequiredError(
                "Candidate preview rendering still requires operator confirmation"
            )
        ceiling = state.get("candidate_hard_ceiling", int(str(guard["hardCeiling"])))
        requested_ceiling = resume.get("candidateHardCeiling", ceiling)
        if not isinstance(requested_ceiling, int) or isinstance(requested_ceiling, bool):
            raise WorkflowUserActionRequiredError("The per-run candidate ceiling is invalid")
        if requested_ceiling < int(str(guard["candidateCount"])):
            raise WorkflowUserActionRequiredError(
                f"Raise the per-run candidate ceiling to at least {guard['candidateCount']}"
            )
        return {
            **_entered("analyzer"),
            "candidate_volume_confirmed": True,
            "candidate_hard_ceiling": requested_ceiling,
        }
    return _entered("analyzer")


def route_after_analyzer(state: WorkflowState) -> str:
    if state.get("transcript_chunk_cursor", 0) < state.get("transcript_chunk_count", 0):
        return "analyzer"
    if not state.get("selection_finalized", False):
        return "analyzer"
    return "previewer"


async def previewer(
    state: WorkflowState,
    runtime: Runtime[WorkflowContext],
) -> WorkflowState:
    cursor = state.get("preview_candidate_cursor", 0)
    count = state.get("preview_candidate_count", 0)
    if runtime.context is None or runtime.context.rendering is None:
        return {
            **_entered("previewer"),
            "preview_candidate_cursor": min(cursor + 1, count),
        }
    context, fence = _context(runtime)
    assert context.rendering is not None
    result = await context.rendering.render_preview(state, fence)
    return {**_entered("previewer"), **result}


def route_after_previewer(state: WorkflowState) -> str:
    if state.get("preview_candidate_cursor", 0) < state.get("preview_candidate_count", 0):
        return "previewer"
    return "finalizer"


async def finalizer(
    state: WorkflowState,
    runtime: Runtime[WorkflowContext],
) -> WorkflowState:
    if not state.get("review_complete", False):
        review_payload = interrupt(
            {
                "kind": "review_required",
                "workflowRunId": state["workflow_run_id"],
                "message": "Resolve every candidate or explicitly reject the remainder.",
            }
        )
        if isinstance(review_payload, Mapping) and review_payload.get("reviewComplete") is True:
            state = {**state, "review_complete": True}
        else:
            return {
                **_entered("finalizer"),
                "review_complete": False,
                "approved_clip_cursor": state.get("approved_clip_cursor", 0),
            }
    if runtime.context is None or runtime.context.rendering is None:
        cursor = state.get("approved_clip_cursor", 0)
        count = state.get("approved_clip_count", 0)
        return {
            **_entered("finalizer"),
            "review_complete": True,
            "approved_clip_cursor": min(cursor + 1, count),
        }
    context, fence = _context(runtime)
    assert context.rendering is not None
    result = await context.rendering.render_final(state, fence)
    return {**_entered("finalizer"), "review_complete": True, **result}


def route_after_finalizer(state: WorkflowState) -> str:
    if not state.get("review_complete", False):
        return "finalizer"
    if state.get("approved_clip_cursor", 0) < state.get("approved_clip_count", 0):
        return "finalizer"
    return "publisher"


async def publisher(state: WorkflowState) -> WorkflowState:
    cursor = state.get("publication_cursor", 0)
    count = state.get("publication_count", 0)
    return {
        **_entered("publisher"),
        "publication_cursor": min(cursor + 1, count),
    }


def route_after_publisher(state: WorkflowState) -> str:
    if state.get("publication_cursor", 0) < state.get("publication_count", 0):
        return "publisher"
    return "end"


def build_version_3_graph(checkpointer: BaseCheckpointSaver[Any] | None = None) -> Any:
    builder = StateGraph(WorkflowState, context_schema=WorkflowContext)
    builder.add_node("prober", prober)
    builder.add_node("transcriber", transcriber)
    builder.add_node("analyzer", analyzer)
    builder.add_node("previewer", previewer)
    builder.add_node("finalizer", finalizer)
    builder.add_node("publisher", publisher)
    builder.add_edge(START, "prober")
    builder.add_edge("prober", "transcriber")
    builder.add_edge("transcriber", "analyzer")
    builder.add_conditional_edges(
        "analyzer",
        route_after_analyzer,
        {"analyzer": "analyzer", "previewer": "previewer"},
    )
    builder.add_conditional_edges(
        "previewer",
        route_after_previewer,
        {"previewer": "previewer", "finalizer": "finalizer"},
    )
    builder.add_conditional_edges(
        "finalizer",
        route_after_finalizer,
        {"finalizer": "finalizer", "publisher": "publisher"},
    )
    builder.add_conditional_edges(
        "publisher",
        route_after_publisher,
        {"publisher": "publisher", "end": END},
    )
    return builder.compile(checkpointer=checkpointer)
