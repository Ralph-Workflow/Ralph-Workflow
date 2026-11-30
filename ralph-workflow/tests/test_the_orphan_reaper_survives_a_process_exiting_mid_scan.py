from __future__ import annotations

from typing import TYPE_CHECKING

import psutil

from ralph.process.session_orphan_reaper import PROCESS_SCOPE_ENV, reap_scope_orphans

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    import pytest


class _ExitedWhileItsEnvironmentWasRead:
    pid = 4242

    def ppid(self) -> int:
        return 1

    def environ(self) -> dict[str, str]:
        raise SystemError(
            "<built-in function proc_environ> returned a result with an exception set"
        )


class _ScopedChild:
    pid = 4343

    def ppid(self) -> int:
        return 1

    def environ(self) -> dict[str, str]:
        return {PROCESS_SCOPE_ENV: "scope-under-test", "RALPH_MCP_OWNER_PID": "7"}


def test_a_process_that_exits_while_scanned_does_not_stop_the_reap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def table() -> Iterator[object]:
        yield _ExitedWhileItsEnvironmentWasRead()
        yield _ScopedChild()

    monkeypatch.setattr(psutil, "process_iter", table)
    signalled: list[int] = []
    alive = {4343: True}

    def signal(pid: int, _signum: int) -> None:
        signalled.append(pid)
        alive[pid] = False

    reaped = reap_scope_orphans(
        "scope-under-test",
        owner_pid=7,
        proc_root=tmp_path / "no-proc",
        signal_fn=signal,
        alive_fn=lambda pid: alive.get(pid, False),
        sleep=lambda _seconds: None,
        grace_seconds=0.0,
    )

    assert 4343 in signalled
    assert reaped == 1
