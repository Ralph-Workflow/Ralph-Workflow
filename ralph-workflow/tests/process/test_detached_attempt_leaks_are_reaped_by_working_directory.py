from __future__ import annotations

import os
import shlex
import signal
import subprocess
import sys
import time
from contextlib import suppress
from typing import TYPE_CHECKING

import psutil
import pytest

from ralph.process.session_orphan_reaper import reap_detached_leaks_in

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_detached_process_carrying_another_scope_is_left_alone": (
        "Wait for the scoped child to finish exec before inspecting its environment on macOS."
    ),
}

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(20)]


def _detached_sleeper(cwd: Path) -> int:
    launched = subprocess.run(
        ["/usr/bin/env", "-i", "/bin/sh", "-c", "sleep 300 >/dev/null 2>&1 & echo $!"],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    pid = int(launched.stdout.strip())
    deadline = time.monotonic() + 5
    while psutil.Process(pid).ppid() != 1 and time.monotonic() < deadline:
        time.sleep(0.05)
    return pid


@pytest.fixture
def sleepers() -> Iterator[list[int]]:
    started: list[int] = []
    yield started
    for pid in started:
        with suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)


def _alive(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def test_a_detached_process_an_attempt_left_in_its_scratch_is_reaped(
    tmp_path: Path, sleepers: list[int]
) -> None:
    scratch = (tmp_path / "attempt-scratch").resolve()
    elsewhere = (tmp_path / "another-session").resolve()
    scratch.mkdir()
    elsewhere.mkdir()
    before_the_attempt = _detached_sleeper(scratch)
    sleepers.append(before_the_attempt)
    time.sleep(0.05)
    attempt_started = time.time()
    leaked = _detached_sleeper(scratch)
    unrelated = _detached_sleeper(elsewhere)
    sleepers.extend([leaked, unrelated])

    reaped = reap_detached_leaks_in((scratch,), started_after=attempt_started, grace_seconds=2.0)

    assert reaped == 1
    assert not _alive(leaked)
    assert _alive(unrelated)
    assert _alive(before_the_attempt)


def test_a_detached_process_carrying_another_scope_is_left_alone(
    tmp_path: Path, sleepers: list[int]
) -> None:
    scratch = tmp_path.resolve()
    attempt_started = time.time()
    sleeper = f"{shlex.quote(sys.executable)} -c 'import time; time.sleep(300)'"
    launched = subprocess.run(
        [
            "/usr/bin/env",
            "-i",
            "RALPH_PROCESS_SCOPE=agent-someoneelse",
            "/bin/sh",
            "-c",
            f"{sleeper} >/dev/null 2>&1 & echo $!",
        ],
        cwd=scratch,
        capture_output=True,
        text=True,
        check=True,
    )
    sibling = int(launched.stdout.strip())
    sleepers.append(sibling)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with suppress(psutil.AccessDenied):
            if psutil.Process(sibling).environ().get("RALPH_PROCESS_SCOPE") == "agent-someoneelse":
                break
        time.sleep(0.05)
    else:
        pytest.fail("the detached child never exposed its process scope")

    reaped = reap_detached_leaks_in(
        (scratch,), started_after=attempt_started, scope_id="agent-mine", grace_seconds=2.0
    )

    assert reaped == 0
    assert _alive(sibling)
