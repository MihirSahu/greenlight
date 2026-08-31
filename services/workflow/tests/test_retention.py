from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from greenlight_workflow.config import Settings
from greenlight_workflow.retention import (
    ArtifactCleanupDisabledError,
    ArtifactCleanupPreviewError,
    ArtifactRetentionService,
)


class RetentionRepository:
    def __init__(self, candidates: list[dict[str, Any]]) -> None:
        self.candidates = candidates
        self.marked: list[tuple[object, str]] = []
        self.locked_paths: list[str] = []

    async def list_artifact_cleanup_candidates(
        self,
        retention_days: int,
        batch_size: int,
        lock_connection: object,
    ) -> list[dict[str, Any]]:
        assert retention_days == 30
        assert batch_size == 100
        assert lock_connection is not None
        return self.candidates

    async def lock_artifact_paths_for_cleanup(
        self,
        paths: list[str],
        lock_connection: object,
    ) -> None:
        assert lock_connection is not None
        self.locked_paths = paths

    async def mark_artifact_pruned(
        self,
        artifact: dict[str, Any],
        *,
        reason: str,
        lock_connection: object,
    ) -> bool:
        assert lock_connection is not None
        self.marked.append((artifact["id"], reason))
        return True


class FakeTransaction:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *_args: object) -> None:
        return None


class FakeLockConnection:
    def transaction(self) -> FakeTransaction:
        return FakeTransaction()


def candidate(path: str, checksum: str) -> dict[str, Any]:
    return {
        "id": uuid4(),
        "workflow_run_id": uuid4(),
        "source_id": uuid4(),
        "path": path,
        "checksum": checksum,
        "artifact_type": "analysis_audio",
    }


def settings(tmp_path: Path, *, enabled: bool = False) -> Settings:
    return Settings(
        source_root=tmp_path / "source",
        work_root=tmp_path / "work",
        output_root=tmp_path / "output",
        artifact_cleanup_enabled=enabled,
    )


@pytest.mark.asyncio
async def test_cleanup_preview_never_mutates_artifacts(tmp_path: Path) -> None:
    artifact = tmp_path / "work" / "audio" / "sample.wav"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"audio")
    repository = RetentionRepository([candidate("audio/sample.wav", "a" * 64)])
    service = ArtifactRetentionService(settings(tmp_path), repository)  # type: ignore[arg-type]

    summary = await service.cleanup(
        confirm_deletion=False,
        lock_connection=FakeLockConnection(),  # type: ignore[arg-type]
    )

    assert summary.dry_run
    assert summary.candidate_files == 1
    assert summary.candidate_bytes == 5
    assert artifact.exists()
    assert repository.marked == []
    assert summary.preview_token is not None


@pytest.mark.asyncio
async def test_cleanup_verifies_checksum_before_deleting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifact = tmp_path / "work" / "audio" / "sample.wav"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"audio")
    repository = RetentionRepository([candidate("audio/sample.wav", "a" * 64)])
    service = ArtifactRetentionService(
        settings(tmp_path, enabled=True), repository  # type: ignore[arg-type]
    )

    async def wrong_checksum(_path: Path) -> str:
        return "b" * 64

    monkeypatch.setattr("greenlight_workflow.retention.sha256_file", wrong_checksum)
    preview = await service.cleanup(
        confirm_deletion=False,
        lock_connection=FakeLockConnection(),  # type: ignore[arg-type]
    )
    summary = await service.cleanup(
        confirm_deletion=True,
        preview_token=preview.preview_token,
        lock_connection=FakeLockConnection(),  # type: ignore[arg-type]
    )

    assert artifact.exists()
    assert summary.deleted_files == 0
    assert summary.errors == ["audio/sample.wav: checksum mismatch; artifact preserved"]
    assert repository.marked == []


@pytest.mark.asyncio
async def test_cleanup_deletes_verified_file_and_tombstones_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifact = tmp_path / "work" / "audio" / "sample.wav"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"audio")
    record = candidate("audio/sample.wav", "a" * 64)
    repository = RetentionRepository([record])
    service = ArtifactRetentionService(
        settings(tmp_path, enabled=True), repository  # type: ignore[arg-type]
    )

    async def matching_checksum(_path: Path) -> str:
        return "a" * 64

    monkeypatch.setattr("greenlight_workflow.retention.sha256_file", matching_checksum)
    preview = await service.cleanup(
        confirm_deletion=False,
        lock_connection=FakeLockConnection(),  # type: ignore[arg-type]
    )
    summary = await service.cleanup(
        confirm_deletion=True,
        preview_token=preview.preview_token,
        lock_connection=FakeLockConnection(),  # type: ignore[arg-type]
    )

    assert not artifact.exists()
    assert summary.deleted_files == 1
    assert summary.pruned_records == 1
    assert repository.marked == [(record["id"], "retention_policy")]


@pytest.mark.asyncio
async def test_cleanup_rejects_deletion_when_disabled(tmp_path: Path) -> None:
    service = ArtifactRetentionService(
        settings(tmp_path), RetentionRepository([])  # type: ignore[arg-type]
    )

    with pytest.raises(ArtifactCleanupDisabledError, match="disabled"):
        await service.cleanup(
            confirm_deletion=True,
            lock_connection=FakeLockConnection(),  # type: ignore[arg-type]
        )


@pytest.mark.asyncio
async def test_cleanup_requires_a_preview_token_before_deleting(tmp_path: Path) -> None:
    service = ArtifactRetentionService(
        settings(tmp_path, enabled=True), RetentionRepository([])  # type: ignore[arg-type]
    )

    with pytest.raises(ArtifactCleanupPreviewError, match="required"):
        await service.cleanup(
            confirm_deletion=True,
            lock_connection=FakeLockConnection(),  # type: ignore[arg-type]
        )


@pytest.mark.asyncio
async def test_cleanup_rejects_a_changed_candidate_set(tmp_path: Path) -> None:
    first = candidate("audio/first.wav", "a" * 64)
    second = candidate("audio/second.wav", "b" * 64)
    repository = RetentionRepository([first])
    service = ArtifactRetentionService(
        settings(tmp_path, enabled=True), repository  # type: ignore[arg-type]
    )
    preview = await service.cleanup(
        confirm_deletion=False,
        lock_connection=FakeLockConnection(),  # type: ignore[arg-type]
    )
    repository.candidates = [second]

    with pytest.raises(ArtifactCleanupPreviewError, match="changed"):
        await service.cleanup(
            confirm_deletion=True,
            preview_token=preview.preview_token,
            lock_connection=FakeLockConnection(),  # type: ignore[arg-type]
        )

    assert repository.marked == []
    assert repository.locked_paths == ["audio/first.wav"]


@pytest.mark.asyncio
async def test_cleanup_rejects_tampered_and_expired_preview_tokens(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = RetentionRepository([candidate("audio/sample.wav", "a" * 64)])
    service = ArtifactRetentionService(
        settings(tmp_path, enabled=True), repository  # type: ignore[arg-type]
    )
    monkeypatch.setattr("greenlight_workflow.retention.time.time", lambda: 1_000)
    preview = await service.cleanup(
        confirm_deletion=False,
        lock_connection=FakeLockConnection(),  # type: ignore[arg-type]
    )
    assert preview.preview_token is not None

    with pytest.raises(ArtifactCleanupPreviewError, match="invalid"):
        await service.cleanup(
            confirm_deletion=True,
            preview_token=f"{preview.preview_token}x",
            lock_connection=FakeLockConnection(),  # type: ignore[arg-type]
        )

    monkeypatch.setattr("greenlight_workflow.retention.time.time", lambda: 1_901)
    with pytest.raises(ArtifactCleanupPreviewError, match="expired"):
        await service.cleanup(
            confirm_deletion=True,
            preview_token=preview.preview_token,
            lock_connection=FakeLockConnection(),  # type: ignore[arg-type]
        )
