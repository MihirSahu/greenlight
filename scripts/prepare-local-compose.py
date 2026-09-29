"""Derive container-only database credentials from the existing local .env."""

from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[1]
ENV_PATH = ROOT / ".env"
SECRET_DIR = ROOT / "secrets" / "local-dev"


def value_from_env(path: Path, name: str) -> str:
    if not path.is_file() or path.is_symlink():
        raise ValueError("Expected a regular .env file in the repository root")
    values = [
        line.partition("=")[2].strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.startswith(f"{name}=")
    ]
    if len(values) != 1:
        raise ValueError(f"Expected exactly one {name} entry in .env")
    value = values[0]
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return value


def container_credentials(host_url: str) -> tuple[str, str]:
    parsed = urlsplit(host_url)
    if (
        parsed.scheme not in {"postgresql", "postgres"}
        or parsed.username != "greenlight"
        or parsed.hostname not in {"127.0.0.1", "localhost"}
        or parsed.port != 5432
        or parsed.path != "/greenlight"
        or parsed.query
        or parsed.fragment
        or parsed.password is None
    ):
        raise ValueError("DATABASE_URL must target the existing local greenlight database on port 5432")
    password = unquote(parsed.password)
    if not password or any(character in password for character in "\r\n\0"):
        raise ValueError("DATABASE_URL has an invalid password")
    userinfo = parsed.netloc.rpartition("@")[0]
    container_url = urlunsplit((parsed.scheme, f"{userinfo}@postgres:5432", parsed.path, "", ""))
    return password, container_url


def secure_directory(path: Path) -> None:
    parent = path.parent
    if parent.is_symlink() or not parent.is_dir():
        raise ValueError("The secrets directory must be a regular directory")
    if path.is_symlink():
        raise ValueError("The local development secrets directory cannot be a symlink")
    path.mkdir(mode=0o700, exist_ok=True)
    if not stat.S_ISDIR(path.lstat().st_mode):
        raise ValueError("The local development secrets path must be a directory")
    path.chmod(0o700)


def atomic_secret(path: Path, value: str) -> None:
    if path.is_symlink():
        raise ValueError("A local development secret cannot be a symlink")
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            output.write(value + "\n")
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def main() -> None:
    password, container_url = container_credentials(value_from_env(ENV_PATH, "DATABASE_URL"))
    workflow_token = value_from_env(ENV_PATH, "WORKFLOW_SERVICE_TOKEN")
    if (
        len(workflow_token) < 24
        or workflow_token == "replace-with-a-random-local-token"
        or any(character in workflow_token for character in "\r\n\0")
    ):
        raise ValueError(
            "WORKFLOW_SERVICE_TOKEN in .env must be a non-placeholder value of at least "
            "24 characters for containerized development"
        )
    secure_directory(SECRET_DIR)
    atomic_secret(SECRET_DIR / "postgres_password.txt", password)
    atomic_secret(SECRET_DIR / "database_url.txt", container_url)
    atomic_secret(SECRET_DIR / "workflow_service_token.txt", workflow_token)
    print("Prepared local Compose database credentials from .env.")


if __name__ == "__main__":
    main()
