"""Source preparation and review; approved clips use the independent publication queue.

The finalizer retains the review interrupt position used by v4. A v4 run stopped
at that interrupt can opt into this graph when its first individual approval is
recorded, without replaying preparation or changing the reviewed artifacts.
"""

from collections.abc import Mapping
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from .context import WorkflowContext
from .state import WorkflowState
from .version_3 import (
    _entered,
    analyzer,
    previewer,
    prober,
    route_after_analyzer,
    route_after_previewer,
    transcriber,
)


async def finalizer(state: WorkflowState) -> WorkflowState:
    if not state.get("review_complete", False):
        response = interrupt(
            {
                "kind": "review_required",
                "workflowRunId": state["workflow_run_id"],
                "message": "Approve clips individually to publish; leave other clips pending.",
            }
        )
        if not isinstance(response, Mapping) or response.get("reviewComplete") is not True:
            return {**_entered("finalizer"), "review_complete": False}
    return {**_entered("finalizer"), "review_complete": True}


def build_version_5_graph(checkpointer: BaseCheckpointSaver[Any] | None = None) -> Any:
    builder = StateGraph(WorkflowState, context_schema=WorkflowContext)
    for name, node in (
        ("prober", prober),
        ("transcriber", transcriber),
        ("analyzer", analyzer),
        ("previewer", previewer),
        ("finalizer", finalizer),
    ):
        builder.add_node(name, node)
    builder.add_edge(START, "prober")
    builder.add_edge("prober", "transcriber")
    builder.add_edge("transcriber", "analyzer")
    builder.add_conditional_edges(
        "analyzer", route_after_analyzer, {"analyzer": "analyzer", "previewer": "previewer"}
    )
    builder.add_conditional_edges(
        "previewer", route_after_previewer, {"previewer": "previewer", "finalizer": "finalizer"}
    )
    builder.add_conditional_edges(
        "finalizer",
        lambda state: "end" if state.get("review_complete") else "finalizer",
        {"end": END, "finalizer": "finalizer"},
    )
    return builder.compile(checkpointer=checkpointer)
