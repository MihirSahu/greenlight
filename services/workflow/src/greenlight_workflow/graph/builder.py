from __future__ import annotations

from collections.abc import Callable
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver

from .legacy import build_legacy_graph
from .version_2 import build_version_2_graph
from .version_3 import build_version_3_graph
from .version_4 import build_version_4_graph
from .version_5 import build_version_5_graph

CURRENT_GRAPH_VERSION = "5.0.0"


build_graph = build_version_5_graph


GraphBuilder = Callable[[BaseCheckpointSaver[Any] | None], Any]


class GraphRegistry:
    """Dispatch immutable workflow runs to the graph definition they recorded."""

    def __init__(self) -> None:
        self._builders: dict[str, GraphBuilder] = {
            "1.0.0": build_legacy_graph,
            "2.0.0": build_version_2_graph,
            "3.0.0": build_version_3_graph,
            "4.0.0": build_version_4_graph,
            CURRENT_GRAPH_VERSION: build_version_5_graph,
        }

    @property
    def versions(self) -> tuple[str, ...]:
        return tuple(self._builders)

    def compile(
        self,
        version: str,
        checkpointer: BaseCheckpointSaver[Any] | None = None,
    ) -> Any:
        try:
            builder = self._builders[version]
        except KeyError as error:
            raise ValueError(f"Unsupported graph version: {version}") from error
        return builder(checkpointer)
