from __future__ import annotations

from typing import Any, cast

import pytest

import greenlight_workflow.media_process as media_process


class FakeProcess:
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


@pytest.mark.asyncio
async def test_posix_cleanup_kills_lingering_group_members_after_parent_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = FakeProcess(returncode=0)
    group_signals: list[tuple[int, int]] = []

    def kill_group(process_group: int, signal_number: int) -> None:
        if signal_number == 0:
            raise ProcessLookupError
        group_signals.append((process_group, signal_number))

    monkeypatch.setattr(media_process.os, "killpg", kill_group, raising=False)
    monkeypatch.setattr(media_process.signal, "SIGKILL", 9, raising=False)

    await media_process._terminate_process_group(cast(Any, process))

    assert group_signals == [
        (4242, media_process.signal.SIGTERM),
        (4242, media_process.signal.SIGKILL),
    ]


@pytest.mark.asyncio
async def test_posix_cleanup_fails_closed_when_group_termination_is_denied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FailClosed(BaseException):
        pass

    process = FakeProcess(returncode=0)
    reasons: list[str] = []

    def deny_termination(_process_group: int, _signal_number: int) -> None:
        raise PermissionError("denied")

    def fail_closed(reason: str) -> None:
        reasons.append(reason)
        raise FailClosed

    monkeypatch.setattr(media_process.os, "killpg", deny_termination, raising=False)
    monkeypatch.setattr(media_process, "terminate_service_process", fail_closed)

    with pytest.raises(FailClosed):
        await media_process._terminate_process_group(cast(Any, process))

    assert reasons == ["The POSIX process group could not be terminated"]
