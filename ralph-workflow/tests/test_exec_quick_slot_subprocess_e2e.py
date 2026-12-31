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


def _git(folder: Path, *arguments: str) -> str:
    result = run_process("git", list(arguments), options=ProcessRunOptions(cwd=folder))
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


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


def test_a_short_git_read_starts_no_helper_and_leaves_the_index_alone(tmp_path: Path) -> None:
    folder = tmp_path / "repository"
    folder.mkdir()
    helped = tmp_path / "helped"
    helper = tmp_path / "helper"
    helper.write_text(f"#!/bin/sh\necho $0 >> {helped}\n")
    helper.chmod(0o755)
    _git(folder, "init", "-q")
    (folder / "a").write_text("one\n")
    (folder / ".gitattributes").write_text("a diff=helped\n")
    _git(folder, "add", ".")
    _git(folder, "-c", "user.name=x", "-c", "user.email=x@x", "commit", "-qm", "first")
    signed = tmp_path / "signed"
    signed.write_text(
        f"tree {_git(folder, 'rev-parse', 'HEAD^{tree}')}\n"
        "author x <x@x> 1 +0000\ncommitter x <x@x> 1 +0000\n"
        "gpgsig -----BEGIN PGP SIGNATURE-----\n \n x\n -----END PGP SIGNATURE-----\n\nsigned\n"
    )
    _git(folder, "update-ref", "HEAD", _git(folder, "hash-object", "-wt", "commit", str(signed)))
    _git(folder, "config", "pretty.signature", "%G? %s")
    for name in ("diff.external", "diff.helped.textconv", "core.pager", "gpg.program"):
        _git(folder, "config", name, str(helper))
    _git(folder, "config", "log.showSignature", "true")
    (folder / "a").write_text("two\n")
    (folder / ".gitattributes").touch()
    index = (folder / ".git" / "index").read_bytes()

    registry = ExecJobRegistry(auto_register_runtime_hooks=False)
    try:
        for _ in range(EXEC_MAX_RUNNING_JOBS):
            registry.start(["sleep", "60"], capability=_CAPABILITY)
        outputs = []
        for command in (
            ["git", "diff"],
            ["git", "log", "--pretty=signature"],
            ["sh", "-c", "cd . && git diff | cat && git status --short && git show && git log -p"],
        ):
            job_id = registry.start(command, capability=_CAPABILITY, cwd=str(folder))
            result = registry.wait(job_id, wait_ms=5_000, capability=_CAPABILITY)
            assert isinstance(result, JobResult)
            assert result.returncode == 0
            outputs.append(str(result.output["stdout"]))
    finally:
        registry.shutdown_all("session_end")
    assert "+two" in outputs[0]
    assert "signed" in outputs[1]
    assert "+two" in outputs[2]
    assert "+one" in outputs[2]
    assert not helped.exists()
    assert (folder / ".git" / "index").read_bytes() == index
