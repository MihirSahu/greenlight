"""Frozen node and routing contract for graph version 2.0.0."""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import interrupt

from .context import WorkflowContext
from .state import WorkflowState


def _entered(node: str) -> WorkflowState:
    return {"current_node": node, "phase_trace": [node]}


async def prober(
    state: WorkflowState,
    runtime: Runtime[WorkflowContext],
) -> WorkflowState:
    if runtime.context is None or runtime.context.ingestion is None:
        return _entered("prober")
    if runtime.context.execution_fence is None:
        raise RuntimeError("Workflow runtime context is missing an execution fence")
    result = await runtime.context.ingestion.probe(state, runtime.context.execution_fence)
    return {**_entered("prober"), **result}


async def transcriber(
    state: WorkflowState,
    runtime: Runtime[WorkflowContext],
) -> WorkflowState:
    if runtime.context is None or runtime.context.ingestion is None:
        return _entered("transcriber")
    if runtime.context.execution_fence is None:
        raise RuntimeError("Workflow runtime context is missing an execution fence")
    result = await runtime.context.ingestion.transcribe(state, runtime.context.execution_fence)
    return {**_entered("transcriber"), **result}


async def analyzer(state: WorkflowState) -> WorkflowState:
    cursor = state.get("transcript_chunk_cursor", 0)
    count = state.get("transcript_chunk_count", 0)
    return {
        **_entered("analyzer"),
        "transcript_chunk_cursor": min(cursor + 1, count),
    }


def route_after_analyzer(state: WorkflowState) -> str:
    if state.get("transcript_chunk_cursor", 0) < state.get("transcript_chunk_count", 0):
        return "analyzer"
    return "previewer"


async def previewer(state: WorkflowState) -> WorkflowState:
    cursor = state.get("preview_candidate_cursor", 0)
    count = state.get("preview_candidate_count", 0)
    return {
        **_entered("previewer"),
        "preview_candidate_cursor": min(cursor + 1, count),
    }


def route_after_previewer(state: WorkflowState) -> str:
    if state.get("preview_candidate_cursor", 0) < state.get("preview_candidate_count", 0):
        return "previewer"
    return "finalizer"


async def finalizer(state: WorkflowState) -> WorkflowState:
    if not state.get("review_complete", False):
        review_payload = interrupt(
            {
                "kind": "review_required",
                "workflowRunId": state["workflow_run_id"],
                "message": "Resolve every candidate or explicitly reject the remainder.",
            }
        )
        if isinstance(review_payload, dict) and review_payload.get("reviewComplete") is True:
            state = {**state, "review_complete": True}
        else:
            return {
                **_entered("finalizer"),
                "review_complete": False,
                "approved_clip_cursor": state.get("approved_clip_cursor", 0),
            }

    cursor = state.get("approved_clip_cursor", 0)
    count = state.get("approved_clip_count", 0)
    return {
        **_entered("finalizer"),
        "review_complete": state.get("review_complete", False),
        "approved_clip_cursor": min(cursor + 1, count),
    }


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


def build_version_2_graph(checkpointer: BaseCheckpointSaver[Any] | None = None) -> Any:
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
