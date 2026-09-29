from __future__ import annotations

import asyncio
import os
import signal
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from .advisory_lock import terminate_service_process


class MediaCommandError(RuntimeError):
    pass


@dataclass(frozen=True)
class CommandResult:
    stdout: bytes
    stderr: bytes


async def run_media_command(
    arguments: Sequence[str],
    *,
    timeout_seconds: float | None = None,
) -> CommandResult:
    """Run a cancellable media child in its own process group."""

    try:
        process = await asyncio.create_subprocess_exec(
            *arguments,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
    except FileNotFoundError as error:
        raise MediaCommandError(f"Required executable was not found: {arguments[0]}") from error

    communicate = process.communicate()
    try:
        if timeout_seconds is None:
            stdout, stderr = await communicate
        else:
            stdout, stderr = await asyncio.wait_for(communicate, timeout_seconds)
    except (asyncio.CancelledError, TimeoutError):
        await _terminate_process_group(process)
        raise

    if process.returncode != 0:
        detail = stderr.decode("utf-8", errors="replace")[-4000:].strip()
        raise MediaCommandError(
            f"{Path(arguments[0]).name} exited with code {process.returncode}: {detail}"
        )
    return CommandResult(stdout=stdout, stderr=stderr)


async def _terminate_process_group(process: asyncio.subprocess.Process) -> None:
    try:
        killpg = cast(Any, os).killpg
        killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    except OSError:
        terminate_service_process("The POSIX process group could not be terminated")
    try:
        # Stay inside ExecutorAdvisoryLock's 500 ms fail-closed allowance.
        await asyncio.wait_for(process.wait(), timeout=0.2)
    except TimeoutError:
        pass
    try:
        killpg = cast(Any, os).killpg
        sigkill = cast(Any, signal).SIGKILL
        killpg(process.pid, sigkill)
    except ProcessLookupError:
        pass
    except OSError:
        terminate_service_process("The POSIX process group could not be force-terminated")
    if process.returncode is None:
        try:
            await asyncio.wait_for(process.wait(), timeout=0.1)
        except TimeoutError:
            terminate_service_process("The POSIX process-group leader remained active")
    await _verify_posix_process_group_exit(process.pid)


async def _verify_posix_process_group_exit(process_group: int) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 0.1
    while True:
        try:
            killpg = cast(Any, os).killpg
            killpg(process_group, 0)
        except ProcessLookupError:
            return
        except OSError:
            terminate_service_process("POSIX process-group termination could not be verified")
        if loop.time() >= deadline:
            terminate_service_process("The POSIX process group remained active after SIGKILL")
        await asyncio.sleep(0.01)
