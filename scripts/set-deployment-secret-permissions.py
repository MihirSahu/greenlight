"""Grant the Linux container UID read access to owner-managed deployment secrets."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SECRET_NAMES = (
    "postgres_password.txt",
    "database_url.txt",
    "workflow_service_token.txt",
    "youtube_encryption_key.txt",
    "openai_api_key.txt",
    "youtube_client_secret.txt",
)
SERVICE_UID = 1001


def require_acl_support() -> str:
    if sys.platform != "linux" or (command := shutil.which("setfacl")) is None:
        raise ValueError(
            "Run on the Linux deployment host with setfacl installed (Debian/Ubuntu: sudo apt-get install acl)"
        )
    return command


def secret_directory(value: str) -> Path:
    candidate = Path(value).expanduser()
    path = Path(
        os.path.abspath(candidate if candidate.is_absolute() else ROOT / candidate)
    )
    if not path.is_relative_to(ROOT) or path == ROOT:
        raise ValueError("The secrets directory must be inside the repository")
    cursor = ROOT
    for component in path.relative_to(ROOT).parts:
        cursor /= component
        if cursor.is_symlink():
            raise ValueError("The secrets directory cannot contain symbolic links")
    return path


def secure_secrets(directory: Path, setfacl: str) -> None:
    paths = [directory / name for name in SECRET_NAMES]
    # Validate every target before changing any permissions.
    for path in paths:
        if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError(f"Expected a regular, unlinked secret file: {path.name}")
    subprocess.run(
        [setfacl, "--remove-all", "--remove-default", str(directory)], check=True
    )
    directory.chmod(0o700)
    for path in paths:
        # File secrets are individual bind mounts. The host-only parent stays 0700;
        # only the five app secrets need an ACL for the non-root container user.
        acl = "u::rw-,g::---,o::---"
        if path.name != "postgres_password.txt":
            acl = f"u::rw-,u:{SERVICE_UID}:r--,g::---,m::r--,o::---"
        subprocess.run([setfacl, "--set", acl, str(path)], check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?", default="secrets")
    parser.add_argument("--check", action="store_true", help="Check prerequisites only")
    arguments = parser.parse_args()
    try:
        command = require_acl_support()
        if not arguments.check:
            secure_secrets(secret_directory(arguments.directory), command)
            print("Deployment secret permissions prepared for service UID 1001.")
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from error


if __name__ == "__main__":
    main()
