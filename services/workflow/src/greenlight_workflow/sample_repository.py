"""File-backed processing records for samples. This adapter cannot write domain tables.

The processing services need a small subset of WorkflowRepository. Keep their scratch
records here so reusing ingestion/selection/rendering never creates a production run,
candidate, review decision, artifact, or upload.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

from .artifact_store import ArtifactStore
from .ingestion import sha256_file
from .repository import WorkflowRepository


def write_json(store: ArtifactStore, path: Path, value: object) -> None:
    path = store.prepare(path)
    temporary = store.prepare(path.with_name(f".{path.name}.{uuid4().hex}.tmp"))
    try:
        temporary.write_text(json.dumps(value, default=str), encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class SampleRepository:
    def __init__(
        self,
        production: WorkflowRepository,
        production_store: ArtifactStore,
        store: ArtifactStore,
        source: Mapping[str, Any],
        configuration: dict[str, Any],
        cache_key: str,
    ) -> None:
        self.production = production
        self.production_store = production_store
        self.store = store
        self.source = dict(source)
        self.configuration = configuration
        self.catalog_path = store.root / "cache" / f"{cache_key}.json"
        self.catalog: dict[str, Any] = {"artifacts": [], "transcript": None, "candidates": []}
        if self.catalog_path.is_file():
            self.catalog = json.loads(store.resolve(store.relative(self.catalog_path)).read_bytes())
        self.candidates: list[dict[str, Any]] = []

    def processing_repository(self) -> WorkflowRepository:
        # Deliberately do not inherit WorkflowRepository: unsupported operations fail
        # closed with AttributeError instead of falling through to domain writes.
        return cast(WorkflowRepository, self)

    def save(self) -> None:
        write_json(self.store, self.catalog_path, self.catalog)

    async def import_transcript(self, path: str, checksum: str) -> str:
        original = self.production_store.resolve(path)
        if await sha256_file(original) != checksum:
            raise ValueError("The source transcript checksum does not match")
        destination, observed = self.store.write_content_addressed(
            self.store.root / "sources" / str(self.source["id"]) / "transcript" / "imported",
            original.read_bytes(),
            ".json",
        )
        if observed != checksum:
            raise ValueError("The transcript changed while it was being copied")
        return self.store.relative(destination)

    async def get_ingestion_inputs(self, *_args: object) -> dict[str, Any]:
        return {**self.source, "configuration": self.configuration}

    async def persist_probe(self, **values: Any) -> None:
        self.source["technical_metadata"] = values["technical_metadata"]

    async def find_cached_transcript(self, source_id: UUID, config_hash: str) -> Any:
        cached = self.catalog.get("transcript")
        if cached and cached["configuration_hash"] == config_hash:
            return cached
        index = self.store.root / "transcripts" / str(source_id) / f"{config_hash}.json"
        if index.is_file():
            return json.loads(self.store.resolve(self.store.relative(index)).read_bytes())
        cached = await self.production.find_cached_transcript(source_id, config_hash)
        if cached is None:
            return None
        try:
            path = await self.import_transcript(
                str(cached["artifact_path"]), str(cached["checksum"])
            )
        except (OSError, RuntimeError, ValueError):
            return None
        return {**cached, "artifact_path": path}

    async def persist_transcript(self, **values: Any) -> UUID:
        transcript_id = uuid4()
        self.catalog["transcript"] = {**values, "id": str(transcript_id)}
        write_json(
            self.store,
            self.store.root
            / "transcripts"
            / str(values["source_id"])
            / f"{values['configuration_hash']}.json",
            self.catalog["transcript"],
        )
        self.save()
        return transcript_id

    async def find_cached_artifact(self, *_args: object) -> None:
        return None

    async def persist_analysis_audio(self, **_values: Any) -> None:
        # The checksum-verified transcript is reusable; analysis WAVs are scratch.
        pass

    async def get_analysis_inputs(self, *_args: object) -> dict[str, Any]:
        transcript = self.catalog["transcript"]
        return {**self.source, **transcript, "configuration": self.configuration}

    async def persist_processing_artifact(self, **values: Any) -> UUID:
        artifact_id = uuid4()
        self.catalog["artifacts"].append(
            {**values, "id": str(artifact_id), "path": values["artifact_path"]}
        )
        self.save()
        return artifact_id

    async def find_processing_artifact(
        self, _run_id: UUID, artifact_type: str, configuration_hash: str, **filters: Any
    ) -> Any:
        for artifact in reversed(self.catalog["artifacts"]):
            if (
                artifact["artifact_type"] == artifact_type
                and artifact["configuration_hash"] == configuration_hash
                and all(
                    str(artifact.get(key, artifact.get("metadata", {}).get(_camel(key))))
                    == str(value)
                    for key, value in filters.items()
                )
            ):
                return artifact
        return None

    async def list_processing_artifacts(
        self, _run_id: UUID, artifact_type: str, configuration_hash: str
    ) -> list[dict[str, Any]]:
        # Match production: keep the latest response per chunk even when
        # regeneration writes a different content-addressed path.
        unique = {
            row["metadata"].get("chunkOrdinal"): row
            for row in self.catalog["artifacts"]
            if row["artifact_type"] == artifact_type
            and row["configuration_hash"] == configuration_hash
        }
        return sorted(unique.values(), key=lambda row: row["metadata"].get("chunkOrdinal", 0))

    async def persist_candidates(self, **values: Any) -> None:
        self.candidates = list(values["candidates"])
        self.catalog["candidates"] = self.candidates
        self.catalog["candidate_transcript_checksum"] = self.catalog["transcript"]["checksum"]
        self.save()

    async def persist_generated_metadata(self, **_values: Any) -> None:
        # render_sample receives the generated metadata directly; no domain edits.
        pass

    async def get_candidate_artifact(
        self, _run_id: UUID, candidate_id: UUID, artifact_id: UUID, artifact_type: str
    ) -> Any:
        return next(
            (
                row
                for row in self.catalog["artifacts"]
                if row["id"] == str(artifact_id)
                and str(row.get("clip_candidate_id")) == str(candidate_id)
                and row["artifact_type"] == artifact_type
            ),
            None,
        )


def _camel(value: str) -> str:
    first, *rest = value.split("_")
    return first + "".join(part.title() for part in rest)
