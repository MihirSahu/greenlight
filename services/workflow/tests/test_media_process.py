from __future__ import annotations

from typing import Any, cast

import pytest

import greenlight_workflow.media_process as media_process


class FakeWindowsProcess:
    def __init__(self, returncode: int | None = None) -> None:
        self.pid = 4242
        self.returncode = returncode
        self.signals: list[int] = []
        self.wait_calls = 0

    def send_signal(self, signal_number: int) -> None:
        self.signals.append(signal_number)

    async def wait(self) -> int:
        self.wait_calls += 1
        self.returncode = 1
        return self.returncode


class FakeTreeKiller:
    returncode = 0

    async def wait(self) -> int:
        return self.returncode

    def kill(self) -> None:
        raise AssertionError("taskkill should complete inside the cleanup deadline")


def test_windows_media_job_is_created_once(monkeypatch: pytest.MonkeyPatch) -> None:
    created: list[int] = []

    def create_job() -> int:
        created.append(91)
        return 91

    monkeypatch.setattr(media_process.os, "name", "nt")
    monkeypatch.setattr(media_process, "_windows_job_handle", None)
    monkeypatch.setattr(media_process, "_create_windows_process_job", create_job)

    media_process._ensure_windows_process_job()
    media_process._ensure_windows_process_job()

    assert created == [91]
    assert media_process._windows_job_handle == 91


@pytest.mark.asyncio
@pytest.mark.parametrize("initial_returncode", [None, 0])
async def test_windows_cancellation_force_kills_the_complete_process_tree(
    monkeypatch: pytest.MonkeyPatch,
    initial_returncode: int | None,
) -> None:
    process = FakeWindowsProcess(initial_returncode)
    killer_arguments: list[object] = []

    async def create_tree_killer(*arguments: object, **_kwargs: object) -> FakeTreeKiller:
        killer_arguments.extend(arguments)
        return FakeTreeKiller()

    monkeypatch.setattr(media_process.os, "name", "nt")
    monkeypatch.setattr(
        media_process.asyncio,
        "create_subprocess_exec",
        create_tree_killer,
    )

    await media_process._terminate_process_group(cast(Any, process))

    assert process.signals == []
    assert killer_arguments == ["taskkill", "/PID", "4242", "/T", "/F"]
    assert process.returncode == 1


@pytest.mark.asyncio
async def test_posix_cleanup_kills_lingering_group_members_after_parent_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = FakeWindowsProcess(returncode=0)
    group_signals: list[tuple[int, int]] = []

    def kill_group(process_group: int, signal_number: int) -> None:
        if signal_number == 0:
            raise ProcessLookupError
        group_signals.append((process_group, signal_number))

    monkeypatch.setattr(media_process.os, "name", "posix")
    monkeypatch.setattr(media_process.os, "killpg", kill_group, raising=False)
    monkeypatch.setattr(media_process.signal, "SIGKILL", 9, raising=False)

    await media_process._terminate_process_group(cast(Any, process))

    assert group_signals == [
        (4242, media_process.signal.SIGTERM),
        (4242, media_process.signal.SIGKILL),
    ]


@pytest.mark.asyncio
async def test_windows_cleanup_fails_closed_when_tree_termination_is_unverifiable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FailedTreeKiller(FakeTreeKiller):
        returncode = 128

    class FailClosed(BaseException):
        pass

    process = FakeWindowsProcess(returncode=0)
    reasons: list[str] = []

    async def create_tree_killer(*_args: object, **_kwargs: object) -> FailedTreeKiller:
        return FailedTreeKiller()

    def fail_closed(reason: str) -> None:
        reasons.append(reason)
        raise FailClosed

    monkeypatch.setattr(media_process.os, "name", "nt")
    monkeypatch.setattr(media_process.asyncio, "create_subprocess_exec", create_tree_killer)
    monkeypatch.setattr(media_process, "terminate_service_process", fail_closed)

    with pytest.raises(FailClosed):
        await media_process._terminate_process_group(cast(Any, process))

    assert reasons == ["Windows process-tree termination could not be verified"]
    assert process.wait_calls == 0


@pytest.mark.asyncio
async def test_posix_cleanup_fails_closed_when_group_termination_is_denied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FailClosed(BaseException):
        pass

    process = FakeWindowsProcess(returncode=0)
    reasons: list[str] = []

    def deny_termination(_process_group: int, _signal_number: int) -> None:
        raise PermissionError("denied")

    def fail_closed(reason: str) -> None:
        reasons.append(reason)
        raise FailClosed

    monkeypatch.setattr(media_process.os, "name", "posix")
    monkeypatch.setattr(media_process.os, "killpg", deny_termination, raising=False)
    monkeypatch.setattr(media_process, "terminate_service_process", fail_closed)

    with pytest.raises(FailClosed):
        await media_process._terminate_process_group(cast(Any, process))

    assert reasons == ["The POSIX process group could not be terminated"]
