from __future__ import annotations

from contextlib import asynccontextmanager
from uuid import uuid4

import pytest

from greenlight_workflow.artifact_store import ArtifactPathError
from greenlight_workflow.config import Settings
from greenlight_workflow.source_reset import SourceResetService


class ResetRepository:
    def __init__(self, source_id, clip_ids):
        self.source_id = source_id
        self.clip_ids = clip_ids
        self.committed = False
        self.fail_commit = False

    @asynccontextmanager
    async def delete_source_runs(self, source_id, **kwargs):
        assert source_id == self.source_id
        yield {
            "sourceId": str(source_id),
            "deletedRuns": 1,
            "deletedClips": len(self.clip_ids),
            "clipIds": list(self.clip_ids),
        }
        if self.fail_commit:
            raise RuntimeError("commit failed")
        self.committed = True
        self.clip_ids = []


def fixture(tmp_path):
    source_id, clip_id, other_id = uuid4(), str(uuid4()), str(uuid4())
    settings = Settings(
        source_root=tmp_path / "sources",
        work_root=tmp_path / "work",
        output_root=tmp_path / "output",
    )
    files = [
        settings.source_root / "video.mp4",
        settings.work_root / "sources" / str(source_id) / "transcript.json",
        settings.work_root / "clips" / other_id / "preview.mp4",
    ]
    clip = settings.work_root / "clips" / clip_id / "preview.mp4"
    for path in [*files, clip]:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"preserved media")
    repository = ResetRepository(source_id, [clip_id])
    service = SourceResetService(settings, repository)
    return source_id, clip, files, repository, service


@pytest.mark.asyncio
async def test_reset_only_removes_this_sources_clips_after_commit(tmp_path, monkeypatch):
    source_id, clip, preserved, repository, service = fixture(tmp_path)
    import greenlight_workflow.source_reset as module

    original = module.shutil.rmtree

    def remove(path):
        assert repository.committed
        original(path)

    monkeypatch.setattr(module.shutil, "rmtree", remove)
    result = await service.delete_clips(source_id)
    assert result["deletedClips"] == 1
    assert result["warning"] is None
    assert not clip.exists()
    assert all(path.read_bytes() == b"preserved media" for path in preserved)


@pytest.mark.asyncio
async def test_transaction_failure_keeps_files_and_retry_recovers_receipt(tmp_path):
    source_id, clip, _, repository, service = fixture(tmp_path)
    repository.fail_commit = True
    with pytest.raises(RuntimeError, match="commit failed"):
        await service.delete_clips(source_id)
    assert clip.is_file()
    repository.fail_commit = False
    assert (await service.delete_clips(source_id))["warning"] is None
    assert not clip.exists()


@pytest.mark.asyncio
async def test_failed_file_deletion_can_be_retried_after_rows_are_gone(tmp_path, monkeypatch):
    source_id, clip, _, repository, service = fixture(tmp_path)
    import greenlight_workflow.source_reset as module

    original = module.shutil.rmtree

    def fail(path):
        raise PermissionError("read only")

    monkeypatch.setattr(module.shutil, "rmtree", fail)
    assert (await service.delete_clips(source_id))["warning"]
    assert repository.clip_ids == []
    assert clip.is_file()
    monkeypatch.setattr(module.shutil, "rmtree", original)
    assert (await service.delete_clips(source_id))["warning"] is None
    assert not clip.exists()


@pytest.mark.asyncio
async def test_symlink_to_source_media_blocks_commit(tmp_path):
    source_id, clip, preserved, repository, service = fixture(tmp_path)
    clip.unlink()
    clip.parent.rmdir()
    clip.parent.symlink_to(preserved[0].parent, target_is_directory=True)
    with pytest.raises(ArtifactPathError):
        await service.delete_clips(source_id)
    assert not repository.committed
    assert preserved[0].is_file()
