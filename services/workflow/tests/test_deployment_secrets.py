from __future__ import annotations

import os
import runpy
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"


def test_secret_permissions_reject_links_before_changing_files(tmp_path: Path) -> None:
    module = runpy.run_path(str(SCRIPTS / "set-deployment-secret-permissions.py"))
    names = module["SECRET_NAMES"]
    for name in names:
        (tmp_path / name).write_text("test")
    target = tmp_path / names[-1]
    target.unlink()
    target.symlink_to(tmp_path / names[0])
    with pytest.raises(ValueError, match="regular, unlinked"):
        module["secure_secrets"](tmp_path, "must-not-run")
    target.unlink()
    target.hardlink_to(tmp_path / names[0])
    with pytest.raises(ValueError, match="regular, unlinked"):
        module["secure_secrets"](tmp_path, "must-not-run")


@pytest.fixture
def acl_test_root() -> Iterator[Path]:
    # The subprocess UIDs must traverse the fixture. Create our own directory
    # directly in /tmp instead of changing permissions on pytest's ancestors.
    with tempfile.TemporaryDirectory(prefix="greenlight-acl-", dir="/tmp") as directory:
        root = Path(directory)
        root.chmod(0o755)
        yield root


@pytest.mark.skipif(
    sys.platform != "linux" or os.geteuid() != 0 or shutil.which("setfacl") is None,
    reason="Requires the isolated Linux ACL test container running as root",
)
def test_generated_secret_acls_allow_service_uid_and_deny_other_users(acl_test_root: Path) -> None:
    # Use an isolated copy and distinct numeric identities; no real credentials or services.
    repository = acl_test_root / "repository"
    scripts = repository / "scripts"
    scripts.mkdir(parents=True)
    for name in ("new-deployment-secrets.sh", "set-deployment-secret-permissions.py"):
        shutil.copy2(SCRIPTS / name, scripts / name)
    os.chown(repository, 1000, 1000)
    environment = {**os.environ, "PYTHON": sys.executable}
    generated = subprocess.run(
        ["bash", str(scripts / "new-deployment-secrets.sh")],
        env=environment,
        user=1000,
        group=1000,
        extra_groups=[],
        capture_output=True,
        text=True,
    )
    assert generated.returncode == 0, generated.stderr
    directory = repository / "secrets"
    assert directory.stat().st_mode & 0o777 == 0o700
    before = {path.name: path.read_bytes() for path in directory.iterdir()}
    repeated = subprocess.run(
        ["bash", str(scripts / "new-deployment-secrets.sh")],
        env=environment,
        user=1000,
        group=1000,
        extra_groups=[],
        capture_output=True,
    )
    assert repeated.returncode != 0
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == before

    # Replacing a credential simulates an editor discarding its ACL; repair restores it.
    secret = directory / "database_url.txt"
    secret.chmod(0o600)
    subprocess.run(
        [sys.executable, str(scripts / "set-deployment-secret-permissions.py")],
        user=1000,
        group=1000,
        extra_groups=[],
        check=True,
        capture_output=True,
    )
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == before

    # A bind mount exposes each file without exposing the host-only parent directory.
    # Hard links in an accessible directory reproduce the same inode permission check.
    mounted = acl_test_root / "mounted"
    mounted.mkdir(mode=0o755)
    for path in directory.iterdir():
        exposed = mounted / path.name
        exposed.hardlink_to(path)
        for uid in (1001, 1002):
            can_read = (
                subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        "import sys; open(sys.argv[1], 'rb').read()",
                        str(exposed),
                    ],
                    user=uid,
                    group=uid,
                    extra_groups=[],
                    capture_output=True,
                ).returncode
                == 0
            )
            assert can_read == (uid == 1001 and path.name != "postgres_password.txt")
        can_write = (
            subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import os, sys; os.close(os.open(sys.argv[1], os.O_WRONLY))",
                    str(exposed),
                ],
                user=1001,
                group=1001,
                extra_groups=[],
                capture_output=True,
            ).returncode
            == 0
        )
        assert not can_write
