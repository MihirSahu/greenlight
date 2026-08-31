from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def discover_media_files(source_root: Path, extensions: frozenset[str]) -> list[str]:
    return sorted(
        (
            path.relative_to(source_root).as_posix()
            for path in source_root.rglob("*")
            if path.is_file() and path.suffix.casefold() in extensions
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
