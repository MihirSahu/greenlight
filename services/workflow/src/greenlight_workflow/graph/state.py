from __future__ import annotations

import operator
from collections.abc import Mapping
from typing import Annotated, Any, TypedDict


class WorkflowState(TypedDict, total=False):
    workflow_run_id: str
    source_id: str
    graph_version: str
    config_revision: int
    current_node: str
    transcript_id: str
    source_duration_ms: int
    source_technical_metadata: dict[str, Any]
    transcript_chunk_cursor: int
    transcript_chunk_count: int
    transcript_chunk_manifest_path: str
    transcript_chunk_manifest_checksum: str
    analysis_configuration_hash: str
    selection_finalized: bool
    candidate_volume_confirmed: bool
    candidate_hard_ceiling: int
    preview_candidate_cursor: int
    preview_candidate_count: int
    review_complete: bool
    approved_clip_cursor: int
    approved_clip_count: int
    publication_cursor: int
    publication_count: int
    phase_trace: Annotated[list[str], operator.add]


def execution_fence_from_config(config: Mapping[str, object]) -> int:
    """Read the current claim fence without persisting it in graph state."""

    configurable = config.get("configurable")
    if not isinstance(configurable, Mapping):
        raise RuntimeError("LangGraph runtime configuration is missing configurable values")
    execution_fence = configurable.get("execution_fence")
    if not isinstance(execution_fence, int) or isinstance(execution_fence, bool):
        raise RuntimeError("LangGraph runtime configuration is missing an execution fence")
    return execution_fence
