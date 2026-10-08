"""Source-scoped local clip cleanup that preserves publication history."""

from __future__ import annotations

import json
import shutil
from uuid import UUID

from .artifact_store import ArtifactPathError, ArtifactStore, canonical_json
from .config import Settings
from .repository import WorkflowRepository


class SourceResetService:
    def __init__(self, settings: Settings, repository: WorkflowRepository) -> None:
        self.settings = settings
        self.repository = repository
        self.store = ArtifactStore(settings.work_root)

    async def delete_clips(self, source_id: UUID) -> dict[str, object]:
        # Receipts survive partial cleanup so retrying also removes orphaned files.
        # Each receipt is scoped to a source; no shared transcription caches are removed.
        async with self.repository.delete_source_runs(
            source_id,
            lock_key=self.settings.workflow_advisory_lock_key,
            checkpoint_schema=self.settings.langgraph_schema,
        ) as result:
            directory = self.store.root / "source-resets" / str(source_id)
            self.store.prepare(directory / ".reset-check")
            receipts = set(directory.glob("*.json"))
            receipt, _ = self.store.write_content_addressed(
                directory, canonical_json({"clipIds": result["clipIds"]}), ".json"
            )
            receipts.add(receipt)
            # Validate all paths before committing the database reset.
            clip_directories = set()
            for item in receipts:
                if item.is_symlink():
                    raise ArtifactPathError("Cleanup receipts cannot be symbolic links")
                value = json.loads(item.read_text())
                for clip_id in value["clipIds"]:
                    directory = self.store.root / "clips" / str(UUID(clip_id))
                    # prepare rejects symlinked parents, including clips/<id>.
                    self.store.prepare(directory / ".reset-check")
                    clip_directories.add(directory)
        # The DB transaction has committed. New runs get new clip UUIDs, so their
        # output cannot collide with these directories even if they start now.
        warning = None
        try:
            for directory in clip_directories:
                self.store.prepare(directory / ".reset-check")
                shutil.rmtree(directory)
            for item in receipts:
                item.unlink(missing_ok=True)
        except (OSError, ArtifactPathError):
            warning = (
                "Publication and analytics history was kept, but some clip files remain. "
                "Click Delete clips again to retry cleanup."
            )
        return {
            "sourceId": str(source_id),
            "deletedRuns": result["deletedRuns"],
            "deletedClips": result["deletedClips"],
            "warning": warning,
        }
