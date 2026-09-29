"""Reject local Compose bind mounts that could modify or hide source media."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


def mounted_directory(
    services: dict[str, Any], service: str, target: str, *, read_only: bool = False
) -> Path:
    mounts = services[service]["volumes"]
    matches = [mount for mount in mounts if mount.get("target") == target]
    if len(matches) != 1 or matches[0].get("type") != "bind":
        raise ValueError(f"Expected one {service} bind mount at {target}")
    if read_only and matches[0].get("read_only") is not True:
        raise ValueError(f"The {service} bind mount at {target} must be read-only")
    path = Path(matches[0]["source"])
    if not path.is_dir():
        raise ValueError(f"The host directory for {target} does not exist: {path}")
    return path.resolve(strict=True)


def validate(services: dict[str, Any]) -> None:
    source = mounted_directory(services, "workflow", "/data/sources", read_only=True)
    work = mounted_directory(services, "workflow", "/data/work")
    output = mounted_directory(services, "workflow", "/data/output")
    web_work = mounted_directory(services, "web", "/data/work", read_only=True)
    if web_work != work:
        raise ValueError("Web and workflow must mount the same host WORK_ROOT")
    for name, path, other_name, other in (
        ("SOURCE_ROOT", source, "WORK_ROOT", work),
        ("SOURCE_ROOT", source, "OUTPUT_ROOT", output),
        ("WORK_ROOT", work, "OUTPUT_ROOT", output),
    ):
        if path.is_relative_to(other) or other.is_relative_to(path):
            raise ValueError(f"Host {name} and {other_name} must not overlap")


if __name__ == "__main__":
    try:
        validate(json.load(sys.stdin)["services"])
    except (KeyError, TypeError, ValueError) as error:
        raise SystemExit(f"Invalid local Compose media mounts: {error}") from error
