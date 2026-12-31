from __future__ import annotations

import os
import signal
import sys
import textwrap
import time
from typing import TYPE_CHECKING

import pytest

from ralph.executor._process_run_options import ProcessRunOptions
from ralph.executor.process import TIMEOUT_EXIT_CODE, run_process
from ralph.process.manager import ManagedProcess, SpawnOptions, get_process_manager

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(5)]

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_completed_exec_leaves_no_orphaned_grandchild": (
        "the test waits until the grandchild is gone instead of asserting that it goes within 0.4 s; "
        "a survivor sleeps 600 s, so the per-test limit, which grows with host load, fails the test"
    ),
    "test_timed_out_exec_leaves_no_orphaned_grandchild": (
        "the 0.15 s timeout starts once the grandchild exists, because on a busy host it could end "
        "before the script had forked; the test then waits until the grandchild is gone, and a "
        "survivor sleeps 600 s, so the per-test limit fails the test. A second case has a grandchild "
        "whose own parent has exited, which only the reaping of the whole group finds"
    ),
}

_ORPHAN_MAKER = textwrap.dedent(
    """
    import os, sys, time
    pid = os.fork()
    if pid == 0:
        # Grandchild: outlive the exec call. It stays in the child's process
        # group, exactly like a forked Minitest/parallel worker — it does NOT
        # setsid() away, which no real worker does either.
        # Release the inherited stdout/stderr pipes first, or communicate()
        # blocks on them until this process exits and the call never returns.
        for fd in (0, 1, 2):
            try:
                os.close(fd)
            except OSError:
                pass
        time.sleep(600)
        sys.exit(0)
    sys.stdout.write(str(pid) + "\\n")
    sys.stdout.flush()
    """
).strip()

_HANGS = "\nopen(sys.argv[1], 'w').close()\ntime.sleep(600)\n"
_ORPHAN_MAKER_HANGS = _ORPHAN_MAKER + _HANGS

_PARENTLESS_ORPHAN_MAKER_HANGS = (
    textwrap.dedent(
        """
        import os, sys, time
        parent = os.fork()
        if parent == 0:
            pid = os.fork()
            if pid == 0:
                for fd in (0, 1, 2):
                    os.close(fd)
                time.sleep(600)
                os._exit(0)
            os.write(1, f"{pid}\\n".encode())
            os._exit(0)
        os.waitpid(parent, 0)
        """
    ).strip()
    + _HANGS
)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _wait_gone(pid: int) -> None:
    while _alive(pid):
        time.sleep(0.005)


def _reap_if_survived(pid: int) -> None:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.kill(pid, sig)
        except (ProcessLookupError, PermissionError):
            return
        time.sleep(0.005)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process-tree semantics")
def test_completed_exec_leaves_no_orphaned_grandchild() -> None:
    result = run_process(
        sys.executable,
        ["-c", _ORPHAN_MAKER],
        options=ProcessRunOptions(timeout=5.0),
    )

    assert result.returncode == 0
    grandchild = int(result.stdout.strip())
    try:
        _wait_gone(grandchild)
    finally:
        _reap_if_survived(grandchild)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process-tree semantics")
@pytest.mark.parametrize(
    "script",
    [
        pytest.param(_ORPHAN_MAKER_HANGS, id="its-parent-runs"),
        pytest.param(_PARENTLESS_ORPHAN_MAKER_HANGS, id="its-parent-exited"),
    ],
)
def test_timed_out_exec_leaves_no_orphaned_grandchild(
    script: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    has_a_grandchild = tmp_path / "has-a-grandchild"
    manager = get_process_manager()
    spawn = manager.spawn

    def spawn_until_it_has_a_grandchild(
        command: Sequence[str], options: SpawnOptions
    ) -> ManagedProcess:
        process = spawn(command, options)
        while not has_a_grandchild.exists() and process.poll() is None:
            time.sleep(0.005)
        return process

    monkeypatch.setattr(manager, "spawn", spawn_until_it_has_a_grandchild)

    result = run_process(
        sys.executable,
        ["-c", script, str(has_a_grandchild)],
        options=ProcessRunOptions(timeout=0.15),
    )

    assert result.returncode == TIMEOUT_EXIT_CODE
    grandchild = int(result.stdout.strip())
    try:
        _wait_gone(grandchild)
    finally:
        _reap_if_survived(grandchild)
