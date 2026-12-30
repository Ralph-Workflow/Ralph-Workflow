from __future__ import annotations

import time
from typing import TYPE_CHECKING

import psutil
import pytest

from ralph.executor import run_process
from ralph.executor.process import ProcessRunOptions
from ralph.mcp.tools import ExecJobRegistry, JobResult
from ralph.timeout_defaults import EXEC_MAX_RUNNING_JOBS, EXEC_QUICK_JOB_MAX_S
from tests.test_exec_jobs import FakeClock

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(20)]

_CAPABILITY = "ProcessExecBounded"


def _until(condition: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + 5.0
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.005)
    return condition()


def _git(folder: Path, *arguments: str) -> None:
    result = run_process("git", list(arguments), options=ProcessRunOptions(cwd=folder))
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("command", [["git", "grep", "x"], ["git", "ls-files"]])
def test_the_stop_after_ten_seconds_ends_a_hook_and_its_children(
    tmp_path: Path, command: list[str]
) -> None:
    folder = tmp_path / "repository"
    folder.mkdir()
    (folder / "a").write_text("x\n")
    hook = tmp_path / "hook"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    _git(folder, "init", "-q")
    _git(folder, "config", "core.fsmonitor", str(hook))
    _git(folder, "add", "a")
    _git(folder, "update-index", "--fsmonitor")
    started = tmp_path / "started"
    hook.write_text(f"#!/bin/sh\nsleep 60 &\necho $$ $! done > {started}\nwait\n")

    clock = FakeClock(1000.0)
    registry = ExecJobRegistry(
        clock=clock, auto_register_runtime_hooks=False, background_sampler=False
    )
    try:
        for _ in range(EXEC_MAX_RUNNING_JOBS):
            registry.start(["sleep", "60"], capability=_CAPABILITY)
        job_id = registry.start(command, capability=_CAPABILITY, cwd=str(folder))
        assert _until(lambda: started.exists() and "done" in started.read_text())
        pids = [int(word) for word in started.read_text().split()[:2]]
        assert all(psutil.pid_exists(pid) for pid in pids)

        clock.advance(EXEC_QUICK_JOB_MAX_S)
        registry.step_job(job_id)

        result = registry.wait(job_id, wait_ms=0, capability=_CAPABILITY)
        assert isinstance(result, JobResult)
        assert result.kill_cause == "quick_slot"
        assert _until(lambda: not any(psutil.pid_exists(pid) for pid in pids))
    finally:
        registry.shutdown_all("session_end")
