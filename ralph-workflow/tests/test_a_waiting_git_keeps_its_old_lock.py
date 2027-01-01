from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ralph.git.lock_recovery import lock_has_no_live_holder, reap_stale_locks

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = [
    pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc"),
    pytest.mark.subprocess_e2e,
    pytest.mark.timeout_seconds(30),
]

_OVER_AN_HOUR = 5000.0
_BOOTED = 1_000_000

_UNREADABLE = """
import ctypes, sys, time
libc = ctypes.CDLL(None)
libc.prctl(15, sys.argv[1].encode(), 0, 0, 0)
libc.prctl(4, 0, 0, 0, 0)
print("ready", flush=True)
time.sleep(60)
"""


@pytest.fixture
def started() -> Iterator[list[subprocess.Popen[bytes]]]:
    processes: list[subprocess.Popen[bytes]] = []
    yield processes
    for process in processes:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def _let_an_hour_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    real_time = time.time
    monkeypatch.setattr(time, "time", lambda: real_time() + _OVER_AN_HOUR)


def _wait_for(path: Path) -> None:
    deadline = time.monotonic() + 10
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert path.exists()


def test_a_commit_waiting_in_a_hook_keeps_its_lock(
    tmp_git_repo: Path,
    tmp_path: Path,
    started: list[subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    in_the_hook = tmp_path / "in-the-hook"
    hook = tmp_git_repo / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\n: > '{in_the_hook}'\nexec sleep 60\n", encoding="utf-8")
    hook.chmod(0o755)
    command = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
    command += ["-c", f"core.hooksPath={hook.parent}", "commit", "-a", "--allow-empty", "-m", "x"]
    started.append(subprocess.Popen(command, cwd=tmp_git_repo, start_new_session=True))
    _wait_for(in_the_hook)
    lock = tmp_git_repo / ".git" / "index.lock"
    assert lock.exists()
    _let_an_hour_pass(monkeypatch)

    assert lock_has_no_live_holder(lock, lock.parent) == "unknown"
    assert reap_stale_locks(lock.parent) == []
    assert lock.exists()


@pytest.mark.parametrize(("name", "stays"), [("git", True), ("other", False)])
def test_only_an_unreadable_git_keeps_an_old_lock(
    tmp_git_repo: Path,
    tmp_path: Path,
    started: list[subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    stays: bool,
) -> None:
    process = subprocess.Popen(
        [sys.executable, "-I", "-c", _UNREADABLE, name],
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        start_new_session=True,
    )
    started.append(process)
    assert process.stdout is not None
    assert process.stdout.readline() == b"ready\n"
    if os.access(f"/proc/{process.pid}/fd", os.R_OK):
        pytest.skip("this user can read every process")
    lock = tmp_git_repo / ".git" / "index.lock"
    lock.write_text("", encoding="utf-8")
    _let_an_hour_pass(monkeypatch)

    assert reap_stale_locks(lock.parent) == ([] if stays else [lock])
    assert lock.exists() is stays


def _process(proc_root: Path, pid: int, comm: str, cwd: Path, started_at: float) -> Path:
    folder = proc_root / str(pid)
    (folder / "fd").mkdir(parents=True)
    (folder / "comm").write_text(f"{comm}\n", encoding="utf-8")
    (folder / "cmdline").write_bytes(b"git\x00commit\x00")
    (folder / "environ").write_bytes(b"")
    (folder / "cwd").symlink_to(cwd)
    (folder / "status").write_text(f"State:\tS\nUid:\t{os.getuid()}\n", encoding="utf-8")
    ticks = int((started_at - _BOOTED) * os.sysconf("SC_CLK_TCK"))
    fields = " ".join(["S", *["0"] * 18, str(ticks)])
    (folder / "stat").write_text(f"{pid} ({comm}) {fields}\n", encoding="utf-8")
    return folder


@pytest.fixture
def old_lock(tmp_path: Path) -> Path:
    lock = tmp_path / "repo" / ".git" / "index.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("", encoding="utf-8")
    then = time.time() - _OVER_AN_HOUR
    os.utime(lock, (then, then))
    (tmp_path / "proc").mkdir()
    (tmp_path / "proc" / "stat").write_text(f"cpu 0\nbtime {_BOOTED}\n", encoding="utf-8")
    return lock


def _verdict(tmp_path: Path, lock: Path, cwd: Path, started_after: float, *command: str) -> str:
    cwd.mkdir(exist_ok=True)
    folder = _process(tmp_path / "proc", 77, "git", cwd, lock.stat().st_mtime + started_after)
    (folder / "cmdline").write_bytes("".join(f"{arg}\0" for arg in command).encode())
    return lock_has_no_live_holder(lock, lock.parent, proc_root=tmp_path / "proc")


@pytest.mark.parametrize(
    ("started_after", "folder", "verdict"),
    [
        pytest.param(-10.0, "repo", "unknown", id="before-the-lock"),
        pytest.param(30.0, "repo", "unknown", id="within-the-tolerance"),
        pytest.param(600.0, "repo", "dead", id="after-the-lock"),
        pytest.param(-10.0, "elsewhere", "dead", id="another-repository"),
    ],
)
def test_a_running_git_counts_if_its_start_and_folder_fit(
    tmp_path: Path, old_lock: Path, started_after: float, folder: str, verdict: str
) -> None:
    found = _verdict(tmp_path, old_lock, tmp_path / folder, started_after, "git", "commit")

    assert found == verdict


@pytest.mark.parametrize(
    ("command", "verdict"),
    [
        pytest.param(["git", "status"], "unknown", id="status-refreshes-the-index"),
        pytest.param(["git", "diff"], "unknown", id="diff-refreshes-the-index"),
        pytest.param(["git", "describe", "--dirty"], "unknown", id="describe-dirty"),
        pytest.param(["git", "lg"], "unknown", id="alias"),
        pytest.param(["git", "--attr-source", "log", "commit"], "unknown", id="unknown-option"),
        pytest.param(["git", "-C", "log", "commit"], "unknown", id="folder-named-log"),
        pytest.param([], "unknown", id="empty-command-line"),
        pytest.param(["git", "log"], "dead", id="log-in-a-pager"),
        pytest.param(["git", "-C", "/repo", "log"], "dead", id="log-with-a-folder"),
        pytest.param(["git", "-c", "a.b=c", "--no-pager", "log"], "dead", id="log-with-options"),
        pytest.param(["git", "fsmonitor--daemon", "run"], "dead", id="file-watcher"),
    ],
)
def test_only_a_command_that_surely_takes_no_lock_is_ruled_out(
    tmp_path: Path, old_lock: Path, command: list[str], verdict: str
) -> None:
    assert _verdict(tmp_path, old_lock, tmp_path / "repo", -10.0, *command) == verdict


def test_an_orphan_is_removable_among_many_unreadable_processes(
    tmp_path: Path, old_lock: Path
) -> None:
    folders = [
        _process(tmp_path / "proc", pid, "worker", tmp_path, old_lock.stat().st_mtime - 10)
        for pid in range(100, 140)
    ]
    try:
        for folder in folders:
            (folder / "fd").chmod(0)
            (folder / "environ").chmod(0)
        found = lock_has_no_live_holder(old_lock, old_lock.parent, proc_root=tmp_path / "proc")
    finally:
        for folder in folders:
            (folder / "fd").chmod(0o700)
            (folder / "environ").chmod(0o600)

    assert found == "dead"
