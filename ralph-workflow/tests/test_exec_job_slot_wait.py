from __future__ import annotations

from pathlib import Path

import pytest

from ralph.mcp.tools import ExecJobError, JobSnapshot
from ralph.mcp.tools.exec import ExecutionError, handle_exec_command
from ralph.mcp.tools.unsafe_exec import handle_unsafe_exec
from ralph.timeout_defaults import EXEC_MAX_RUNNING_JOBS, EXEC_SLOT_WAIT_MS
from tests.mock_session import MockSession
from tests.mock_workspace_root import MockWorkspaceRoot
from tests.test_exec_jobs import _TestEnv

_CAPABILITY = "ProcessExecBounded"

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_short_command_runs_once_a_slot_frees": "a plain file read now has its own extra slot, so the test uses a command that still needs a normal slot",
    "test_a_command_is_refused_when_no_slot_frees_in_time": "a plain file read now has its own extra slot, so the test uses a command that still needs a normal slot",
    "test_a_slot_wait_is_not_counted_as_job_runtime": "a plain file read now has its own extra slot, so the test uses a command that still needs a normal slot",
    "test_the_slot_wait_is_charged_to_the_first_reply": "a plain file read now has its own extra slot, so the test uses a command that still needs a normal slot",
    "test_a_waiting_command_does_not_start_after_shutdown": "a plain file read now has its own extra slot, so the test uses a command that still needs a normal slot",
    "test_a_command_that_arrives_after_a_shutdown_still_runs": "a plain file read now has its own extra slot, so the test uses a command that still needs a normal slot",
    "test_exec_waits_for_a_slot_before_refusing": "a plain file read now has its own extra slot, so the test uses a command that still needs a normal slot",
    "test_unsafe_exec_waits_for_a_slot_before_refusing": "a plain file read now has its own extra slot, so the test uses a command that still needs a normal slot",
}


class _Pauses:
    def __init__(self) -> None:
        self.env = _TestEnv(slot_pause=self)
        self.waited_s = 0.0
        self.finish_after_s: float | None = None
        self.shut_down_on_pause = False
        self.jobs = [
            self.env.registry.start(["long_gate"], capability=_CAPABILITY)
            for _ in range(EXEC_MAX_RUNNING_JOBS)
        ]

    def __call__(self, seconds: float) -> None:
        self.waited_s += seconds
        self.env.clock.advance(seconds)
        if self.shut_down_on_pause:
            self.env.registry.shutdown_all("session_end")
        if self.finish_after_s is not None and self.waited_s >= self.finish_after_s:
            next(iter(self.env.procs.values())).finish(0)
            self.env.registry.step_job(self.jobs[0])


def test_a_short_command_runs_once_a_slot_frees() -> None:
    pauses = _Pauses()
    pauses.finish_after_s = 1.0

    job_id = pauses.env.registry.start(["make"], capability=_CAPABILITY, slot_wait_ms=5_000)

    assert pauses.env.registry.is_running(job_id)
    assert 1.0 <= pauses.waited_s < 5.0


def test_a_command_is_refused_when_no_slot_frees_in_time() -> None:
    pauses = _Pauses()

    with pytest.raises(ExecJobError, match="Running job limit exceeded"):
        pauses.env.registry.start(["make"], capability=_CAPABILITY, slot_wait_ms=5_000)

    assert pauses.waited_s == pytest.approx(5.0)


def test_a_slot_wait_is_not_counted_as_job_runtime() -> None:
    pauses = _Pauses()
    pauses.finish_after_s = 2.0

    job_id = pauses.env.registry.start(["make"], capability=_CAPABILITY, slot_wait_ms=5_000)
    snapshot = pauses.env.registry.wait(job_id, wait_ms=0, capability=_CAPABILITY)

    assert isinstance(snapshot, JobSnapshot)
    assert snapshot.elapsed_s == 0.0


def test_the_slot_wait_is_charged_to_the_first_reply() -> None:
    pauses = _Pauses()
    pauses.finish_after_s = 4.0
    registry = pauses.env.registry
    job_id = registry.start(["make"], capability=_CAPABILITY, slot_wait_ms=5_000)

    snapshot = registry.wait(job_id, wait_ms=4_000, capability=_CAPABILITY)

    assert isinstance(snapshot, JobSnapshot)


def test_a_waiting_command_does_not_start_after_shutdown() -> None:
    pauses = _Pauses()
    pauses.shut_down_on_pause = True

    with pytest.raises(ExecJobError, match="shut down"):
        pauses.env.registry.start(["make"], capability=_CAPABILITY, slot_wait_ms=5_000)

    assert len(pauses.env.procs) == EXEC_MAX_RUNNING_JOBS


def test_a_command_that_arrives_after_a_shutdown_still_runs() -> None:
    env = _TestEnv()
    env.registry.shutdown_all("session_end")

    job_id = env.registry.start(["make"], capability=_CAPABILITY)

    assert env.registry.is_running(job_id)


def test_exec_waits_for_a_slot_before_refusing(tmp_path: Path) -> None:
    pauses = _Pauses()

    with pytest.raises(ExecutionError, match=f"(?s)make.*{pauses.jobs[0]}.*exec_cancel"):
        handle_exec_command(
            MockSession({_CAPABILITY}),
            MockWorkspaceRoot(tmp_path),
            {"command": "make test"},
            registry=pauses.env.registry,
        )

    assert pauses.waited_s == pytest.approx(EXEC_SLOT_WAIT_MS / 1000.0)


def test_unsafe_exec_waits_for_a_slot_before_refusing(tmp_path: Path) -> None:
    pauses = _Pauses()

    with pytest.raises(ExecutionError, match=f"(?s)make.*{pauses.jobs[0]}.*exec_cancel"):
        handle_unsafe_exec(
            MockSession({"ProcessExecUnbounded"}),
            MockWorkspaceRoot(tmp_path),
            {"command": "make test"},
            registry=pauses.env.registry,
        )

    assert pauses.waited_s == pytest.approx(EXEC_SLOT_WAIT_MS / 1000.0)
