from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts/clean-slate.py"
spec = importlib.util.spec_from_file_location("clean_slate", SCRIPT)
assert spec and spec.loader
clean = importlib.util.module_from_spec(spec)
spec.loader.exec_module(clean)


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    monkeypatch.setattr(clean, "ROOT", tmp_path)
    for name in ("sources", "work", "output", "scripts"):
        (tmp_path / name).mkdir()
    shutil.copyfile(SCRIPT.with_suffix(".sql"), tmp_path / "scripts/clean-slate.sql")
    (tmp_path / "sources/video.mp4").write_bytes(b"original media")
    (tmp_path / "work/cache").write_bytes(b"cached response")
    (tmp_path / "output/clip.mp4").write_bytes(b"render")
    config = {
        "name": "greenlight-local",
        "services": {
            "workflow": {
                "volumes": [
                    {
                        "type": "bind",
                        "source": str(tmp_path / name),
                        "target": f"/data/{name}",
                        "read_only": name == "sources",
                    }
                    for name in ("sources", "work", "output")
                ]
            }
        },
    }
    calls = []

    def command(*args, input=None):
        calls.append((args, input))
        if args[:2] == ("docker", "inspect"):
            return json.dumps(
                [
                    {
                        "Id": "postgres-id",
                        "Config": {
                            "Labels": {
                                "com.docker.compose.project": "greenlight-local",
                                "com.docker.compose.service": "postgres",
                            }
                        },
                        "Mounts": [
                            {
                                "Destination": "/var/lib/postgresql/data",
                                "Type": "volume",
                                "Name": "greenlight-postgres-dev-data",
                            }
                        ],
                    }
                ]
            )
        if args[-4:] == ("ps", "--all", "--quiet", "postgres"):
            return "postgres-id"
        return ""

    monkeypatch.setattr(clean, "command", command)
    return tmp_path, config, calls, command


def test_reset_preserves_media_and_only_starts_database(checkout):
    root, config, calls, _ = checkout
    before = clean.source_snapshot(root / "sources")
    clean.reset(config, clean.validate_paths(config))
    assert clean.source_snapshot(root / "sources") == before
    assert not list((root / "work").iterdir())
    assert not list((root / "output").iterdir())
    assert [args for args, _ in calls if "start" in args] == [("docker", "start", "postgres-id")]
    assert any(args[-3:] == ("stop", "web", "workflow") for args, _ in calls)
    sql = next(sql for _, sql in calls if sql)
    assert "TRUNCATE public.analytics_snapshots" in sql
    assert "preserved_sources IS DISTINCT FROM" in sql
    assert calls[-2][0][-2:] == ("stop", "postgres")


def test_database_failure_keeps_files_and_stops_database(checkout, monkeypatch):
    root, config, calls, original = checkout

    def fail_sql(*args, input=None):
        if "psql" in args:
            raise subprocess.CalledProcessError(1, args)
        return original(*args, input=input)

    monkeypatch.setattr(clean, "command", fail_sql)
    with pytest.raises(subprocess.CalledProcessError):
        clean.reset(config, clean.validate_paths(config))
    assert (root / "work/cache").is_file()
    assert (root / "output/clip.mp4").is_file()
    assert calls[-1][0][-2:] == ("stop", "postgres")


@pytest.mark.parametrize("unsafe", ["overlap", "symlink", "tracked", "project", "schema"])
def test_unsafe_cleanup_is_rejected(checkout, monkeypatch, unsafe):
    root, config, _, original = checkout
    if unsafe == "overlap":
        config["services"]["workflow"]["volumes"][1]["source"] = str(root / "sources")
    elif unsafe == "symlink":
        shutil.rmtree(root / "work")
        (root / "work").symlink_to(root / "sources", target_is_directory=True)
    elif unsafe == "tracked":
        monkeypatch.setattr(
            clean,
            "command",
            lambda *args, **kw: "work/code.py" if args[0] == "git" else original(*args, **kw),
        )
    elif unsafe == "project":
        config["name"] = "production"
    else:
        config["services"]["workflow"]["environment"] = {"LANGGRAPH_SCHEMA": "custom"}
    with pytest.raises(ValueError):
        clean.validate_paths(config)
    assert (root / "sources/video.mp4").read_bytes() == b"original media"


def test_child_symlink_is_unlinked_without_following_it(checkout):
    root, _, _, _ = checkout
    (root / "work/linked-source").symlink_to(root / "sources", target_is_directory=True)
    clean.clear_directory(root / "work")
    assert (root / "sources/video.mp4").read_bytes() == b"original media"


def test_dry_run_only_reads_configuration(checkout, monkeypatch):
    root, config, calls, original = checkout

    def configured(*args, input=None):
        if args[-3:] == ("config", "--format", "json"):
            return json.dumps(config)
        return original(*args, input=input)

    monkeypatch.setattr(clean, "command", configured)
    monkeypatch.setattr(clean.sys, "argv", [str(SCRIPT), "--dry-run"])
    clean.main()
    assert all(args[0] == "git" for args, _ in calls)
    assert (root / "work/cache").is_file()


def test_file_cleanup_failure_still_stops_database(checkout, monkeypatch):
    _, config, calls, _ = checkout

    def fail_cleanup(root):
        raise PermissionError("Cannot delete generated file")

    monkeypatch.setattr(clean, "clear_directory", fail_cleanup)
    with pytest.raises(PermissionError):
        clean.reset(config, clean.validate_paths(config))
    assert calls[-1][0][-2:] == ("stop", "postgres")


def test_another_database_container_blocks_reset(checkout, monkeypatch):
    root, config, calls, original = checkout

    def other_database(*args, input=None):
        if "volume=greenlight-postgres-dev-data" in args:
            return "another-container-id"
        return original(*args, input=input)

    monkeypatch.setattr(clean, "command", other_database)
    with pytest.raises(ValueError, match="other containers"):
        clean.reset(config, clean.validate_paths(config))
    assert not any("start" in args or sql for args, sql in calls)
    assert (root / "work/cache").is_file()
