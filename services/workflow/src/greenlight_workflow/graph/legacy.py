from __future__ import annotations

from typing import Any, cast

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from .state import WorkflowState


def _legacy_entered(node: str) -> WorkflowState:
    return {"current_node": node, "phase_trace": [node]}


async def legacy_prober(_state: WorkflowState) -> WorkflowState:
    return _legacy_entered("prober")


async def legacy_transcriber(_state: WorkflowState) -> WorkflowState:
    return _legacy_entered("transcriber")


async def legacy_analyzer(state: WorkflowState) -> WorkflowState:
    cursor = state.get("transcript_chunk_cursor", 0)
    count = state.get("transcript_chunk_count", 0)
    return {
        **_legacy_entered("analyzer"),
        "transcript_chunk_cursor": min(cursor + 1, count),
    }


def legacy_route_after_analyzer(state: WorkflowState) -> str:
    if state.get("transcript_chunk_cursor", 0) < state.get("transcript_chunk_count", 0):
        return "analyzer"
    return "previewer"


async def legacy_previewer(state: WorkflowState) -> WorkflowState:
    cursor = state.get("preview_candidate_cursor", 0)
    count = state.get("preview_candidate_count", 0)
    return {
        **_legacy_entered("previewer"),
        "preview_candidate_cursor": min(cursor + 1, count),
    }


def legacy_route_after_previewer(state: WorkflowState) -> str:
    if state.get("preview_candidate_cursor", 0) < state.get("preview_candidate_count", 0):
        return "previewer"
    return "finalizer"


async def legacy_finalizer(state: WorkflowState) -> WorkflowState:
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
                **_legacy_entered("finalizer"),
                "review_complete": False,
                "approved_clip_cursor": state.get("approved_clip_cursor", 0),
            }

    cursor = state.get("approved_clip_cursor", 0)
    count = state.get("approved_clip_count", 0)
    return {
        **_legacy_entered("finalizer"),
        "review_complete": state.get("review_complete", False),
        "approved_clip_cursor": min(cursor + 1, count),
    }


def legacy_route_after_finalizer(state: WorkflowState) -> str:
    if not state.get("review_complete", False):
        return "finalizer"
    if state.get("approved_clip_cursor", 0) < state.get("approved_clip_count", 0):
        return "finalizer"
    return "publisher"


async def legacy_publisher(state: WorkflowState) -> WorkflowState:
    cursor = state.get("publication_cursor", 0)
    count = state.get("publication_count", 0)
    return {
        **_legacy_entered("publisher"),
        "publication_cursor": min(cursor + 1, count),
    }


def legacy_route_after_publisher(state: WorkflowState) -> str:
    if state.get("publication_cursor", 0) < state.get("publication_count", 0):
        return "publisher"
    return "end"


def build_legacy_graph(checkpointer: BaseCheckpointSaver[Any] | None = None) -> Any:
    builder = StateGraph(WorkflowState)
    builder.add_node("prober", cast(Any, legacy_prober))
    builder.add_node("transcriber", cast(Any, legacy_transcriber))
    builder.add_node("analyzer", legacy_analyzer)
    builder.add_node("previewer", legacy_previewer)
    builder.add_node("finalizer", legacy_finalizer)
    builder.add_node("publisher", legacy_publisher)
    builder.add_edge(START, "prober")
    builder.add_edge("prober", "transcriber")
    builder.add_edge("transcriber", "analyzer")
    builder.add_conditional_edges(
        "analyzer",
        legacy_route_after_analyzer,
        {"analyzer": "analyzer", "previewer": "previewer"},
    )
    builder.add_conditional_edges(
        "previewer",
        legacy_route_after_previewer,
        {"previewer": "previewer", "finalizer": "finalizer"},
    )
    builder.add_conditional_edges(
        "finalizer",
        legacy_route_after_finalizer,
        {"finalizer": "finalizer", "publisher": "publisher"},
    )
    builder.add_conditional_edges(
        "publisher",
        legacy_route_after_publisher,
        {"publisher": "publisher", "end": END},
    )
    return builder.compile(checkpointer=checkpointer)
