#!/usr/bin/env python3
"""Reset the default local Compose checkout without touching source media."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def command(*args: str, input: str | None = None) -> str:
    result = subprocess.run(
        args,
        cwd=ROOT,
        input=input,
        text=True,
        capture_output=True,
        check=True,
    )
    return result.stdout.strip()


def compose(*args: str) -> str:
    return command(str(ROOT / "scripts/local-compose.sh"), *args)


def validate_paths(config: dict) -> tuple[Path, Path, Path]:
    if config.get("name") != "greenlight-local":
        raise ValueError("Only the greenlight-local Compose project is supported")
    services = config["services"]
    paths = []
    for name in ("sources", "work", "output"):
        target = f"/data/{name}"
        mounts = [v for v in services["workflow"]["volumes"] if v["target"] == target]
        expected = ROOT / name
        if (
            len(mounts) != 1
            or mounts[0]["type"] != "bind"
            or Path(mounts[0]["source"]) != expected
            or not expected.is_dir()
            or expected.resolve() != expected
        ):
            raise ValueError(
                f"Cleanup requires an ordinary checkout directory: {expected}"
            )
        if name == "sources" and not mounts[0].get("read_only"):
            raise ValueError("The source mount must be read-only")
        paths.append(expected)
    env = services["workflow"].get("environment", {})
    if str(env.get("WORKFLOW_ADVISORY_LOCK_KEY", "738508925")) != "738508925":
        raise ValueError("Non-default workflow advisory lock is not supported")
    if env.get("LANGGRAPH_SCHEMA", "langgraph") != "langgraph":
        raise ValueError("Non-default LangGraph schema is not supported")
    if command("git", "ls-files", "--", "work", "output"):
        raise ValueError("Refusing to delete tracked files in work/ or output/")
    for root in paths[1:]:
        for directory, subdirs, _ in os.walk(root, followlinks=False):
            for path in [
                Path(directory),
                *(Path(directory) / child for child in subdirs),
            ]:
                if not path.is_symlink() and path.is_mount():
                    raise ValueError(f"Refusing to clear a mounted filesystem: {path}")
    return tuple(paths)


def source_snapshot(source: Path) -> dict:
    return {
        str(path.relative_to(source)): (path.stat().st_size, path.stat().st_mtime_ns)
        for path in source.rglob("*")
        if path.is_file()
    }


def clear_directory(root: Path) -> None:
    for child in root.iterdir():
        if child.is_symlink() or child.is_file():
            child.unlink()
        elif child.is_dir():
            shutil.rmtree(child)
        else:
            raise ValueError(f"Unexpected file type: {child}")


def reset(config: dict, paths: tuple[Path, Path, Path]) -> None:
    source, work, output = paths
    # Require an initialized stack; never create a database or run migrations here.
    postgres = compose("ps", "--all", "--quiet", "postgres")
    if not postgres or len(postgres.splitlines()) != 1:
        raise ValueError(
            "Expected one existing local PostgreSQL container; set up Compose first"
        )
    info = json.loads(command("docker", "inspect", postgres))[0]
    labels = info["Config"].get("Labels", {})
    if (
        labels.get("com.docker.compose.project") != "greenlight-local"
        or labels.get("com.docker.compose.service") != "postgres"
    ):
        raise ValueError("Unexpected PostgreSQL container identity")
    data_mounts = [
        m for m in info["Mounts"] if m["Destination"] == "/var/lib/postgresql/data"
    ]
    if (
        len(data_mounts) != 1
        or data_mounts[0].get("Name") != "greenlight-postgres-dev-data"
        or data_mounts[0]["Type"] != "volume"
    ):
        raise ValueError("Unexpected PostgreSQL data volume")
    users = command(
        "docker",
        "ps",
        "--filter",
        "volume=greenlight-postgres-dev-data",
        "--format",
        "{{.ID}}",
    )
    if any(not info["Id"].startswith(item) for item in users.splitlines()):
        raise ValueError(
            "Stop other containers using the local PostgreSQL volume first"
        )
    processes = command("ps", "-axo", "command=")
    if any("greenlight_workflow" in line for line in processes.splitlines()):
        raise ValueError(
            "Stop native workflow processes before running this Compose cleanup"
        )
    before = source_snapshot(source)
    print("Stopping web and workflow containers...", flush=True)
    compose("stop", "web", "workflow")
    try:
        print("Starting/checking PostgreSQL...", flush=True)
        command("docker", "start", postgres)
        deadline = time.monotonic() + 60
        while True:
            try:
                command(
                    "docker",
                    "exec",
                    postgres,
                    "pg_isready",
                    "-U",
                    "greenlight",
                    "-d",
                    "greenlight",
                )
                break
            except subprocess.CalledProcessError:
                if time.monotonic() >= deadline:
                    raise RuntimeError(
                        "PostgreSQL did not become ready within 60 seconds"
                    ) from None
                time.sleep(1)
        # Recheck before committing the destructive database transaction.
        validate_paths(config)
        if source_snapshot(source) != before:
            raise ValueError("Source files changed during preflight; cleanup aborted")
        sql = (ROOT / "scripts/clean-slate.sql").read_text()
        print(
            command(
                "docker",
                "exec",
                "-i",
                postgres,
                "psql",
                "-X",
                "-U",
                "greenlight",
                "-d",
                "greenlight",
                "-v",
                "ON_ERROR_STOP=1",
                input=sql,
            )
        )
        clear_directory(work)
        clear_directory(output)
        if source_snapshot(source) != before:
            raise RuntimeError("Source verification failed")
        print(
            f"Cleared work/ and output/. Preserved {len(before)} source files and saved Settings."
        )
    finally:
        print("Stopping PostgreSQL...", flush=True)
        compose("stop", "postgres")
    if compose("ps", "--status", "running", "--quiet"):
        raise RuntimeError(
            "A local Compose container is still running; check local-compose.sh ps"
        )
    print("Clean slate complete. Project containers are stopped.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--yes", action="store_true", help="skip the confirmation prompt"
    )
    group.add_argument(
        "--dry-run",
        action="store_true",
        help="validate and show scope without changing anything",
    )
    args = parser.parse_args()
    config = json.loads(compose("config", "--format", "json"))
    paths = validate_paths(config)
    print(
        "Delete ALL local runs, clips, reviews, publication records, transcripts, and caches."
    )
    print(f"Empty: {paths[1]} and {paths[2]}")
    print(
        f"Preserve: {paths[0]}, source registrations, Settings, credentials, and database schema."
    )
    print(
        "Existing YouTube videos are not deleted. Web/worker stay stopped; only PostgreSQL may start."
    )
    if args.dry_run:
        print("Dry run only; no services or data changed.")
        return
    if not args.yes:
        if not sys.stdin.isatty():
            raise ValueError(
                "Use --yes for non-interactive cleanup, or --dry-run to inspect"
            )
        if input("Type 'clean slate' to continue: ").strip() != "clean slate":
            print("Cancelled; no services or data changed.")
            return
    reset(config, paths)


if __name__ == "__main__":
    try:
        main()
    except (
        ValueError,
        RuntimeError,
        KeyError,
        OSError,
        subprocess.CalledProcessError,
    ) as error:
        # Do not echo subprocess output: Compose config can contain credentials.
        detail = (
            "A required command failed; cleanup may be partial."
            if isinstance(error, subprocess.CalledProcessError)
            else str(error)
        )
        print(f"Clean slate failed: {detail}", file=sys.stderr)
        sys.exit(1)
