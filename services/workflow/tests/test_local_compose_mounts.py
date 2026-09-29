from __future__ import annotations

import json
import os
import runpy
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "validate-local-compose-mounts.py"
validate = runpy.run_path(str(SCRIPT))["validate"]


def mounted_services(root: Path) -> dict[str, Any]:
    for directory in ("sources", "work", "output"):
        (root / directory).mkdir(exist_ok=True)
    return {
        "workflow": {
            "volumes": [
                {
                    "type": "bind",
                    "source": str(root / "sources"),
                    "target": "/data/sources",
                    "read_only": True,
                },
                {"type": "bind", "source": str(root / "work"), "target": "/data/work"},
                {"type": "bind", "source": str(root / "output"), "target": "/data/output"},
            ]
        },
        "web": {
            "volumes": [
                {
                    "type": "bind",
                    "source": str(root / "work"),
                    "target": "/data/work",
                    "read_only": True,
                }
            ]
        },
    }


def test_local_compose_media_mounts_are_distinct_and_read_only(tmp_path: Path) -> None:
    services = mounted_services(tmp_path)
    validate(services)

    nested = tmp_path / "sources" / "nested"
    nested.mkdir()
    services["workflow"]["volumes"][1]["source"] = str(nested)
    services["web"]["volumes"][0]["source"] = str(nested)
    with pytest.raises(ValueError, match="SOURCE_ROOT and WORK_ROOT must not overlap"):
        validate(services)

    services = mounted_services(tmp_path)
    services["workflow"]["volumes"][0]["read_only"] = False
    with pytest.raises(ValueError, match="sources must be read-only"):
        validate(services)


@pytest.mark.parametrize(
    ("options", "command", "overlap", "expected_calls"),
    [
        ([], ["up", "--detach"], False, 2),
        (["--env-file", "custom env"], ["up"], False, 2),
        (["--env-file", "custom env"], ["up"], True, 1),
        (["--env-file=custom env", "-fextra.yaml", "--profile", "run"], ["up"], False, 2),
        (["-p", "start", "--file", "extra.yaml"], ["run", "--rm", "migrate"], False, 2),
        ([], ["up", "--env-file", "custom env"], False, 0),
        ([], ["up", "--file=extra.yaml"], False, 0),
        ([], ["logs", "-f", "workflow"], False, 1),
        ([], ["run", "-p", "8080:8000", "workflow"], False, 2),
        ([], ["run", "--name", "test", "--env-file", "custom env", "workflow"], False, 0),
        ([], ["run", "--rm", "workflow", "ffmpeg", "-f", "lavfi"], False, 2),
        ([], ["run", "--ansi", "never", "--env-file", "custom env", "workflow"], False, 0),
        ([], ["run", "-de", "VAR=test", "--env-file", "custom env", "workflow"], False, 0),
    ],
)
def test_wrapper_validates_startup_configuration(
    tmp_path: Path,
    options: list[str],
    command: list[str],
    overlap: bool,
    expected_calls: int,
) -> None:
    repository = tmp_path / "repository"
    scripts = repository / "scripts"
    scripts.mkdir(parents=True)
    for name in ("local-compose.sh", SCRIPT.name):
        shutil.copy2(SCRIPT.parent / name, scripts / name)
    default_services = mounted_services(tmp_path)
    custom_services = json.loads(json.dumps(default_services))
    if overlap:
        custom_services["workflow"]["volumes"][1]["source"] = str(tmp_path / "sources")
        custom_services["web"]["volumes"][0]["source"] = str(tmp_path / "sources")
    default_config = tmp_path / "default.json"
    default_config.write_text(json.dumps({"services": default_services}))
    override_config = tmp_path / "override.json"
    override_config.write_text(json.dumps({"services": custom_services}))
    log = tmp_path / "calls.jsonl"
    binary = tmp_path / "bin"
    binary.mkdir()
    docker = binary / "docker"
    # Never invoke Docker: capture launch arguments and simulate config rendering.
    docker.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "with open(os.environ['CALL_LOG'], 'a') as log:\n"
        "    log.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "if sys.argv[-3:] == ['config', '--format', 'json']:\n"
        "    override = any(arg.startswith('--env-file') for arg in sys.argv)\n"
        "    print(Path(os.environ['OVERRIDE' if override else 'DEFAULT']).read_text())\n"
    )
    docker.chmod(0o755)
    result = subprocess.run(
        ["bash", str(scripts / "local-compose.sh"), *options, *command],
        env={
            **os.environ,
            "PATH": f"{binary}{os.pathsep}{os.environ['PATH']}",
            "CALL_LOG": str(log),
            "DEFAULT": str(default_config),
            "OVERRIDE": str(override_config),
        },
        capture_output=True,
        text=True,
    )
    calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    assert len(calls) == expected_calls, result.stderr
    assert (result.returncode == 0) == (expected_calls == 2 or command[0] == "logs")
    prefix = ["compose", "--file", "compose.local.yaml", *options]
    if calls and command[0] != "logs":
        assert calls[0] == [*prefix, "config", "--format", "json"]
    if result.returncode == 0:
        assert calls[-1] == [*prefix, *command]
    elif overlap:
        assert "SOURCE_ROOT and WORK_ROOT must not overlap" in result.stderr
