from __future__ import annotations

import asyncio
import ctypes
import os
import signal
import subprocess
import threading
from collections.abc import Sequence
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from .advisory_lock import terminate_service_process


class MediaCommandError(RuntimeError):
    pass


JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
_windows_job_handle: int | None = None
_windows_job_guard = threading.Lock()


class _IoCounters(ctypes.Structure):
    _fields_ = [
        ("read_operation_count", ctypes.c_ulonglong),
        ("write_operation_count", ctypes.c_ulonglong),
        ("other_operation_count", ctypes.c_ulonglong),
        ("read_transfer_count", ctypes.c_ulonglong),
        ("write_transfer_count", ctypes.c_ulonglong),
        ("other_transfer_count", ctypes.c_ulonglong),
    ]


class _BasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("per_process_user_time_limit", wintypes.LARGE_INTEGER),
        ("per_job_user_time_limit", wintypes.LARGE_INTEGER),
        ("limit_flags", wintypes.DWORD),
        ("minimum_working_set_size", ctypes.c_size_t),
        ("maximum_working_set_size", ctypes.c_size_t),
        ("active_process_limit", wintypes.DWORD),
        ("affinity", ctypes.c_size_t),
        ("priority_class", wintypes.DWORD),
        ("scheduling_class", wintypes.DWORD),
    ]


class _ExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("basic_limit_information", _BasicLimitInformation),
        ("io_info", _IoCounters),
        ("process_memory_limit", ctypes.c_size_t),
        ("job_memory_limit", ctypes.c_size_t),
        ("peak_process_memory_used", ctypes.c_size_t),
        ("peak_job_memory_used", ctypes.c_size_t),
    ]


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

    creationflags = 0
    start_new_session = False
    if os.name == "nt":
        _ensure_windows_process_job()
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        start_new_session = True

    try:
        process = await asyncio.create_subprocess_exec(
            *arguments,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=creationflags,
            start_new_session=start_new_session,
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


def _ensure_windows_process_job() -> None:
    """Put the service in a kill-on-close job inherited by every media descendant."""

    global _windows_job_handle
    if os.name != "nt" or _windows_job_handle is not None:
        return
    with _windows_job_guard:
        if _windows_job_handle is None:
            _windows_job_handle = _create_windows_process_job()


def _create_windows_process_job() -> int:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    raw_handle = kernel32.CreateJobObjectW(None, None)
    if not raw_handle:
        error = ctypes.get_last_error()
        message = "Windows could not create the media containment job"
        raise MediaCommandError(message) from ctypes.WinError(error)
    handle = int(raw_handle)
    limits = _ExtendedLimitInformation()
    limits.basic_limit_information.limit_flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel32.SetInformationJobObject(
        handle,
        JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
        ctypes.byref(limits),
        ctypes.sizeof(limits),
    ):
        error = ctypes.get_last_error()
        kernel32.CloseHandle(handle)
        raise MediaCommandError(
            "Windows could not configure kill-on-close media containment"
        ) from ctypes.WinError(error)
    if not kernel32.AssignProcessToJobObject(handle, kernel32.GetCurrentProcess()):
        error = ctypes.get_last_error()
        kernel32.CloseHandle(handle)
        raise MediaCommandError(
            "Windows could not assign the workflow service to the media containment job"
        ) from ctypes.WinError(error)
    return handle


async def _terminate_process_group(process: asyncio.subprocess.Process) -> None:
    if os.name == "nt":
        await _terminate_windows_process_tree(process)
        return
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


async def _terminate_windows_process_tree(process: asyncio.subprocess.Process) -> None:
    try:
        killer = await asyncio.create_subprocess_exec(
            "taskkill",
            "/PID",
            str(process.pid),
            "/T",
            "/F",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        terminate_service_process("The Windows process tree could not be terminated")
    try:
        killer_returncode = await asyncio.wait_for(killer.wait(), timeout=0.2)
    except TimeoutError:
        killer.kill()
        await killer.wait()
        terminate_service_process("Windows process-tree termination timed out")
    if killer_returncode != 0:
        terminate_service_process("Windows process-tree termination could not be verified")
    try:
        await asyncio.wait_for(process.wait(), timeout=0.1)
    except TimeoutError:
        terminate_service_process("The Windows process tree remained active after taskkill")
