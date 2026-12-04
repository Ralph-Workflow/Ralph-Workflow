from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

import pytest

from ralph.process.manager import (
    LivenessResult,
    ProcessManager,
    ProcessManagerPolicy,
    ProcessRecord,
    ProcessStatus,
)
from ralph.testing.fake_process import FakePsutil, FakePsutilProcess

pytestmark = pytest.mark.timeout_seconds(5)

_FAST_POLICY = ProcessManagerPolicy(
    default_grace_period_s=0.0,
    kill_followup_timeout_s=0.0,
    log_events=False,
    enable_zombie_reaper=False,
)


class _SlowToDiePsutil(FakePsutil):
    def wait_procs(
        self,
        procs: Sequence[object],
        timeout: float | None = None,
    ) -> tuple[list[FakePsutilProcess], list[FakePsutilProcess]]:
        del timeout
        return [], [proc for proc in procs if isinstance(proc, FakePsutilProcess)]


class _AliveUntilRechecked:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, pid: int, *, psutil_mod: object | None = None) -> LivenessResult:
        del pid, psutil_mod
        self.calls += 1
        return LivenessResult.ALIVE if self.calls == 1 else LivenessResult.GONE


def test_survivor_that_exits_before_the_recheck_is_a_successful_kill() -> None:
    psutil = _SlowToDiePsutil()
    psutil._processes = {11: FakePsutilProcess(pid=11)}
    manager = ProcessManager(
        policy=_FAST_POLICY, psutil=psutil, liveness_verifier=_AliveUntilRechecked()
    )
    record = ProcessRecord(
        pid=11,
        pgid=11,
        command=("mcp-server",),
        cwd=None,
        started_at=datetime.now(tz=UTC),
        status=ProcessStatus.RUNNING,
    )
    manager._records[11] = record

    manager._terminate_by_pid(record, grace_period_s=0.0)

    assert record.status == ProcessStatus.KILLED
    assert record.cause == "gone_after_kill"


class _SlowToDieAfterKill(FakePsutilProcess):
    def __init__(self, pid: int) -> None:
        super().__init__(pid=pid)
        self.checks_after_kill = 0

    def terminate(self) -> None:
        pass

    def is_running(self) -> bool:
        if not self._killed:
            return True
        self.checks_after_kill += 1
        return self.checks_after_kill == 1


class _AliveThenGone:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, pid: int, *, psutil_mod: object | None = None) -> LivenessResult:
        del pid, psutil_mod
        self.calls += 1
        return LivenessResult.ALIVE if self.calls == 1 else LivenessResult.GONE


class _ExitedRoot:
    pid = 11

    def poll(self) -> int | None:
        return 143

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        return 143

    def terminate(self) -> None:
        pass

    def kill(self) -> None:
        pass


def test_a_killed_child_that_dies_slowly_after_its_parent_is_still_a_successful_kill() -> None:
    psutil = FakePsutil()
    child = _SlowToDieAfterKill(pid=12)
    root = FakePsutilProcess(pid=11, _children=[child])
    psutil._processes = {11: root, 12: child}
    manager = ProcessManager(policy=_FAST_POLICY, psutil=psutil, liveness_verifier=_AliveThenGone())
    record = ProcessRecord(
        pid=11,
        pgid=11,
        command=("mcp-server",),
        cwd=None,
        started_at=datetime.now(tz=UTC),
        status=ProcessStatus.RUNNING,
    )
    manager._records[11] = record
    manager.record_terminal_reason(11, "interactive_completion")

    manager._escalate_termination_sync(record, _ExitedRoot(), grace_period_s=0.0)

    assert record.status == ProcessStatus.KILLED
    assert child.checks_after_kill >= 2
