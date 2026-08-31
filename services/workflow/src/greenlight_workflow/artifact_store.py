from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4


class ArtifactPathError(RuntimeError):
    pass


def canonical_json(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def configuration_hash(value: object) -> str:
    return sha256_bytes(canonical_json(value))


class ArtifactStore:
    """Small immutable artifact store with symlink-safe path handling."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def resolve(self, relative_path: str, *, must_exist: bool = True) -> Path:
        candidate = (self.root / relative_path).resolve(strict=must_exist)
        if not candidate.is_relative_to(self.root):
            raise ArtifactPathError("Artifact path is outside WORK_ROOT")
        if must_exist and not candidate.is_file():
            raise ArtifactPathError("Artifact does not exist")
        return candidate

    def relative(self, path: Path) -> str:
        resolved = path.resolve(strict=False)
        if not resolved.is_relative_to(self.root):
            raise ArtifactPathError("Artifact path is outside WORK_ROOT")
        return resolved.relative_to(self.root).as_posix()

    def prepare(self, path: Path) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        lexical = Path(os.path.abspath(path))
        if not lexical.is_relative_to(self.root):
            raise ArtifactPathError("Artifact path is outside WORK_ROOT")
        current = self.root
        for component in lexical.parent.relative_to(self.root).parts:
            current /= component
            if current.is_symlink():
                raise ArtifactPathError("Artifact parent cannot be a symbolic link")
            current.mkdir(exist_ok=True)
            if not current.resolve(strict=True).is_relative_to(self.root):
                raise ArtifactPathError("Artifact parent resolves outside WORK_ROOT")
        if lexical.is_symlink() or not lexical.resolve(strict=False).is_relative_to(self.root):
            raise ArtifactPathError("Artifact path cannot be a symbolic link")
        return lexical

    def write_content_addressed(
        self,
        directory: Path,
        content: bytes,
        suffix: str,
    ) -> tuple[Path, str]:
        checksum = sha256_bytes(content)
        path = self.prepare(directory / f"{checksum}{suffix}")
        if path.exists():
            if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == checksum:
                return path, checksum
            raise ArtifactPathError("An immutable artifact path contains different content")
        temporary = self.prepare(path.with_name(f".{path.name}.{uuid4().hex}.tmp"))
        try:
            temporary.write_bytes(content)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        return path, checksum
