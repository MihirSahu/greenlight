from pathlib import Path

import pytest

from greenlight_workflow import file_worker


def test_discovery_includes_nested_media_but_not_directories_or_other_files(tmp_path):
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "talk.MP4").write_bytes(b"video")
    (tmp_path / "notes.txt").write_text("notes")
    (tmp_path / "directory.mp4").mkdir()
    assert file_worker.discover_media_files(tmp_path, frozenset({".mp4"})) == ["nested/talk.MP4"]


def test_directory_enumeration_error_aborts_discovery(tmp_path, monkeypatch):
    def partial_walk(root, *, onerror):
        yield str(root), ["unreadable"], []
        onerror(PermissionError("Cannot enumerate directory"))

    monkeypatch.setattr(file_worker.os, "walk", partial_walk)
    with pytest.raises(PermissionError, match="Cannot enumerate"):
        file_worker.discover_media_files(tmp_path, frozenset({".mp4"}))


def test_unreadable_or_broken_media_path_aborts_discovery(tmp_path: Path):
    (tmp_path / "broken.mp4").symlink_to(tmp_path / "absent.mp4")
    with pytest.raises(FileNotFoundError):
        file_worker.discover_media_files(tmp_path, frozenset({".mp4"}))


def test_discovery_ignores_special_files(tmp_path):
    file_worker.os.mkfifo(tmp_path / "pipe.mp4")
    assert file_worker.discover_media_files(tmp_path, frozenset({".mp4"})) == []
