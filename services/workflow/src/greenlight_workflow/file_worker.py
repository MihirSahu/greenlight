from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
from pathlib import Path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def discover_media_files(source_root: Path, extensions: frozenset[str]) -> list[str]:
    def fail(error: OSError) -> None:
        raise error

    # Path.rglob suppresses directory enumeration errors. Reconciliation requires
    # a complete walk so unreadable directories must fail the scan instead.
    return sorted(
        (
            (Path(directory) / name).relative_to(source_root).as_posix()
            for directory, _, files in os.walk(source_root, onerror=fail)
            for name in files
            if Path(name).suffix.casefold() in extensions
            and stat.S_ISREG((Path(directory) / name).stat().st_mode)
        ),
        key=str.casefold,
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="operation", required=True)
    hash_parser = subparsers.add_parser("hash")
    hash_parser.add_argument("--path", type=Path, required=True)
    discover_parser = subparsers.add_parser("discover")
    discover_parser.add_argument("--root", type=Path, required=True)
    discover_parser.add_argument("--extension", action="append", default=[])
    arguments = parser.parse_args()

    if arguments.operation == "hash":
        print(sha256_file(arguments.path))
        return
    paths = discover_media_files(arguments.root, frozenset(arguments.extension))
    print(json.dumps(paths, ensure_ascii=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
