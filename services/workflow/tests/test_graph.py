from __future__ import annotations

from typing import Any, TypedDict, cast
from uuid import uuid4

import pytest
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

import greenlight_workflow.graph.legacy as legacy_graph
import greenlight_workflow.graph.version_2 as version_2_graph
import greenlight_workflow.graph.version_3 as version_3_graph
import greenlight_workflow.graph.version_4 as version_4_graph
from greenlight_workflow.graph import (
    CURRENT_GRAPH_VERSION,
    GraphRegistry,
    execution_fence_from_config,
)
from greenlight_workflow.graph import (
    build_graph as build_current_graph,
)
from greenlight_workflow.graph.context import WorkflowContext
from greenlight_workflow.workflow_errors import WorkflowUserActionRequiredError

build_graph = version_4_graph.build_version_4_graph


class FenceProbeState(TypedDict):
    resumed: bool


def initial_state(*, review_complete: bool) -> dict[str, object]:
    return {
        "workflow_run_id": str(uuid4()),
        "source_id": str(uuid4()),
        "graph_version": CURRENT_GRAPH_VERSION,
        "config_revision": 1,
        "transcript_chunk_cursor": 0,
        "transcript_chunk_count": 2,
        "preview_candidate_cursor": 0,
        "preview_candidate_count": 2,
        "review_complete": review_complete,
        "approved_clip_cursor": 0,
        "approved_clip_count": 2,
        "publication_cursor": 0,
        "publication_count": 2,
        "phase_trace": [],
    }


@pytest.mark.asyncio
async def test_graph_runs_each_repeatable_unit_sequentially() -> None:
    result = await build_graph().ainvoke(initial_state(review_complete=True))

    assert result["phase_trace"] == [
        "prober",
        "transcriber",
        "analyzer",
        "analyzer",
        "previewer",
        "previewer",
        "finalizer",
        "finalizer",
        "publisher",
        "publisher",
    ]


class PublicationOperations:
    def __init__(self) -> None:
        self.fences: list[int] = []

    async def publish_next(self, state: dict[str, Any], execution_fence: int) -> dict[str, Any]:
        self.fences.append(execution_fence)
        return {
            "publication_cursor": state["publication_count"],
            "publication_count": state["publication_count"],
        }


@pytest.mark.asyncio
async def test_phase_five_graph_dispatches_the_durable_publisher() -> None:
    publishing = PublicationOperations()

    result = await build_graph().ainvoke(
        initial_state(review_complete=True),
        context=WorkflowContext(
            publishing=cast(Any, publishing),
            execution_fence=909,
        ),
    )

    assert publishing.fences == [909]
    assert result["publication_cursor"] == 2


@pytest.mark.asyncio
async def test_graph_supports_more_units_than_langgraph_default_limit() -> None:
    state = initial_state(review_complete=True)
    state["transcript_chunk_count"] = 30

    result = await build_graph().ainvoke(state, config={"recursion_limit": 100})

    assert result["transcript_chunk_cursor"] == 30
    assert result["phase_trace"].count("analyzer") == 30


@pytest.mark.asyncio
async def test_graph_stops_at_review_interrupt() -> None:
    checkpointer = InMemorySaver()
    graph = build_graph(checkpointer)
    config = {"configurable": {"thread_id": str(uuid4())}}

    await graph.ainvoke(initial_state(review_complete=False), config=config)
    snapshot = await graph.aget_state(config)

    assert snapshot.next == ("finalizer",)
    assert snapshot.values["current_node"] == "previewer"


@pytest.mark.asyncio
async def test_incomplete_review_resume_cannot_reach_publisher() -> None:
    checkpointer = InMemorySaver()
    graph = build_graph(checkpointer)
    config = {"configurable": {"thread_id": str(uuid4())}}

    await graph.ainvoke(initial_state(review_complete=False), config=config)
    for _ in range(3):
        await graph.ainvoke(Command(resume={"reviewComplete": False}), config=config)
        snapshot = await graph.aget_state(config)

        assert snapshot.next == ("finalizer",)
        assert snapshot.values["review_complete"] is False
        assert snapshot.values["approved_clip_cursor"] == 0
        assert "publisher" not in snapshot.values["phase_trace"]

    result = await graph.ainvoke(Command(resume={"reviewComplete": True}), config=config)

    assert result["approved_clip_cursor"] == 2
    assert result["publication_cursor"] == 2


def test_graph_registry_rejects_unknown_version() -> None:
    with pytest.raises(ValueError, match="Unsupported graph version"):
        GraphRegistry().compile("99.0.0")


def test_graph_registry_keeps_phase_one_runs_dispatchable() -> None:
    assert GraphRegistry().versions == (
        "1.0.0",
        "2.0.0",
        "3.0.0",
        "4.0.0",
        CURRENT_GRAPH_VERSION,
    )
    from greenlight_workflow.graph.version_5 import build_version_5_graph

    assert build_current_graph is build_version_5_graph
    assert version_3_graph.publisher is not version_4_graph.publisher


@pytest.mark.asyncio
async def test_individual_review_closes_without_batch_rendering_or_publishing() -> None:
    graph = build_current_graph(InMemorySaver())
    config = {"configurable": {"thread_id": str(uuid4())}}
    publishing = PublicationOperations()
    context = WorkflowContext(publishing=cast(Any, publishing), execution_fence=909)
    await graph.ainvoke(initial_state(review_complete=False), config=config, context=context)
    assert (await graph.aget_state(config)).next == ("finalizer",)
    result = await graph.ainvoke(
        Command(resume={"reviewComplete": True}), config=config, context=context
    )
    assert result["review_complete"] is True
    assert (await graph.aget_state(config)).next == ()
    assert publishing.fences == []
    assert "publisher" not in result["phase_trace"]


@pytest.mark.asyncio
async def test_waiting_v4_review_can_resume_in_v5_without_replaying_media_work() -> None:
    checkpointer = InMemorySaver()
    config = {"configurable": {"thread_id": str(uuid4())}}
    await build_graph(checkpointer).ainvoke(initial_state(review_complete=False), config=config)
    graph = build_current_graph(checkpointer)
    before = await graph.aget_state(config)
    result = await graph.ainvoke(Command(resume={"reviewComplete": True}), config=config)
    assert result["phase_trace"] == before.values["phase_trace"] + ["finalizer"]
    assert (await graph.aget_state(config)).next == ()


def test_legacy_graph_owns_frozen_node_implementations() -> None:
    assert legacy_graph.legacy_analyzer is not version_2_graph.analyzer
    assert legacy_graph.legacy_previewer is not version_2_graph.previewer
    assert legacy_graph.legacy_finalizer is not version_2_graph.finalizer
    assert legacy_graph.legacy_publisher is not version_2_graph.publisher


class VolumeGuardAnalysis:
    def volume_guard(self, _state: object) -> dict[str, object]:
        return {
            "kind": "candidate_volume_confirmation",
            "candidateCount": 55,
            "warningThreshold": 50,
            "hardCeiling": 200,
            "requiresRaisedCeiling": False,
            "message": "Confirm previews",
        }


@pytest.mark.asyncio
async def test_phase_three_pauses_before_high_volume_preview_rendering() -> None:
    graph = build_graph(InMemorySaver())
    thread_id = str(uuid4())
    config = {
        "configurable": {"thread_id": thread_id, "execution_fence": 1},
        "recursion_limit": 100,
    }
    state = initial_state(review_complete=False)
    state.update(
        {
            "transcript_chunk_count": 0,
            "selection_finalized": True,
            "preview_candidate_count": 55,
        }
    )
    context = WorkflowContext(analysis=cast(Any, VolumeGuardAnalysis()), execution_fence=1)

    await graph.ainvoke(state, config=config, context=context)
    paused = await graph.aget_state(config)

    assert paused.next == ("analyzer",)
    assert paused.interrupts[0].value["candidateCount"] == 55

    await graph.ainvoke(
        Command(resume={"candidateVolumeConfirmed": True}),
        config=config,
        context=context,
    )
    review = await graph.aget_state(config)

    assert review.next == ("finalizer",)
    assert review.values["candidate_volume_confirmed"] is True


@pytest.mark.asyncio
async def test_volume_confirmation_rejects_a_ceiling_below_the_candidate_count() -> None:
    graph = build_graph(InMemorySaver())
    config = {
        "configurable": {"thread_id": str(uuid4()), "execution_fence": 1},
        "recursion_limit": 100,
    }
    state = initial_state(review_complete=False)
    state.update(
        {
            "transcript_chunk_count": 0,
            "selection_finalized": True,
            "preview_candidate_count": 55,
        }
    )
    context = WorkflowContext(analysis=cast(Any, VolumeGuardAnalysis()), execution_fence=1)
    await graph.ainvoke(state, config=config, context=context)

    with pytest.raises(WorkflowUserActionRequiredError, match="at least 55"):
        await graph.ainvoke(
            Command(
                resume={
                    "candidateVolumeConfirmed": True,
                    "candidateHardCeiling": 10,
                }
            ),
            config=config,
            context=context,
        )
    failed = await graph.aget_state(config)
    assert failed.interrupts[0].value["kind"] == "candidate_volume_confirmation"


@pytest.mark.asyncio
async def test_resumed_node_receives_new_fence_from_runtime_config() -> None:
    observed_fences: list[int] = []

    async def gate(
        _state: FenceProbeState,
        config: RunnableConfig,
    ) -> FenceProbeState:
        interrupt({"kind": "fence_probe"})
        observed_fences.append(execution_fence_from_config(config))
        return {"resumed": True}

    builder = StateGraph(FenceProbeState)
    builder.add_node("gate", gate)
    builder.add_edge(START, "gate")
    builder.add_edge("gate", END)
    graph = builder.compile(checkpointer=InMemorySaver())
    thread_id = str(uuid4())

    await graph.ainvoke(
        {"resumed": False},
        config={
            "configurable": {
                "thread_id": thread_id,
                "execution_fence": 101,
            }
        },
    )
    result = await graph.ainvoke(
        Command(resume=True),
        config={
            "configurable": {
                "thread_id": thread_id,
                "execution_fence": 202,
            }
        },
    )

    assert result["resumed"] is True
    assert observed_fences == [202]
