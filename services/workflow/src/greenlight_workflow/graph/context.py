from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from .state import WorkflowState


class IngestionOperations(Protocol):
    async def probe(self, state: WorkflowState, execution_fence: int) -> WorkflowState: ...

    async def transcribe(self, state: WorkflowState, execution_fence: int) -> WorkflowState: ...


class AnalysisOperations(Protocol):
    async def prepare_chunks(self, state: WorkflowState, execution_fence: int) -> WorkflowState: ...

    async def analyze_chunk(self, state: WorkflowState, execution_fence: int) -> WorkflowState: ...

    async def finalize_candidates(
        self, state: WorkflowState, execution_fence: int
    ) -> WorkflowState: ...

    def volume_guard(self, state: WorkflowState) -> dict[str, object] | None: ...


class RenderingOperations(Protocol):
    async def render_preview(self, state: WorkflowState, execution_fence: int) -> WorkflowState: ...

    async def render_final(self, state: WorkflowState, execution_fence: int) -> WorkflowState: ...


class PublishingOperations(Protocol):
    async def publish_next(self, state: WorkflowState, execution_fence: int) -> WorkflowState: ...


@dataclass(frozen=True)
class WorkflowContext:
    ingestion: IngestionOperations | None = None
    analysis: AnalysisOperations | None = None
    rendering: RenderingOperations | None = None
    publishing: PublishingOperations | None = None
    execution_fence: int | None = None
