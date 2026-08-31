"""Frozen Phase 5 graph contract with durable YouTube publication."""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from .context import WorkflowContext
from .state import WorkflowState
from .version_3 import (
    _context,
    _entered,
    analyzer,
    finalizer,
    previewer,
    prober,
    route_after_analyzer,
    route_after_finalizer,
    route_after_previewer,
    transcriber,
)


async def publisher(
    state: WorkflowState,
    runtime: Runtime[WorkflowContext],
) -> WorkflowState:
    if runtime.context is None or runtime.context.publishing is None:
        cursor = state.get("publication_cursor", 0)
        count = state.get("publication_count", 0)
        return {
            **_entered("publisher"),
            "publication_cursor": min(cursor + 1, count),
        }
    context, fence = _context(runtime)
    assert context.publishing is not None
    result = await context.publishing.publish_next(state, fence)
    return {**_entered("publisher"), **result}


def route_after_publisher(state: WorkflowState) -> str:
    if state.get("publication_cursor", 0) < state.get("publication_count", 0):
        return "publisher"
    return "end"


def build_version_4_graph(checkpointer: BaseCheckpointSaver[Any] | None = None) -> Any:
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
