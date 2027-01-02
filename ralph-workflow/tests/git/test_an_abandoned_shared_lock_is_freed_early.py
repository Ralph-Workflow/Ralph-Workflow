from __future__ import annotations

import os
import time
from concurrent.futures import Future
from typing import TYPE_CHECKING

import pytest

from ralph.git.lock_recovery import (
    lock_has_no_live_holder,
    reap_stale_locks,
    reset_probe_executor,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

_ENGINE = b"/venv/bin/python3\x00-I\x00-c\x00from ralph._launcher_environment import launch\x00"
_SERVER = b"/venv/bin/python3\x00-P\x00-m\x00ralph.mcp.server\x00"
_OTHER = b"/usr/bin/rsync\x00-av\x00"


def _lock(root: Path, name: str, age: float = 20.0) -> Path:
    lock = root / "repo/.git" / name
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.touch()
    then = time.time() - age
    os.utime(lock, (then, then))
    return lock


def _process(root: Path, pid: str, cmdline: bytes, *, cwd: Path, readable: bool = False) -> None:
    folder = root / "proc" / pid
    (folder / "fd").mkdir(parents=True)
    name = cmdline.split(b"\x00")[0].rpartition(b"/")[2].decode()
    (folder / "comm").write_text(f"{name}\n", encoding="utf-8")
    (folder / "cmdline").write_bytes(cmdline)
    (folder / "environ").write_bytes(b"")
    (folder / "cwd").symlink_to(cwd)
    if not readable:
        (folder / "fd").chmod(0)


@pytest.fixture
def closed(tmp_path: Path) -> Iterator[Path]:
    yield tmp_path
    for folder in (tmp_path / "proc").glob("*/fd"):
        folder.chmod(0o755)


def _verdict(root: Path, lock: Path) -> str:
    return lock_has_no_live_holder(
        lock,
        lock.parent,
        proc_root=root / "proc",
        probe_lsof_fuser_fn=lambda _lock, _seconds: "unknown",
    )


@pytest.mark.parametrize(
    ("name", "cmdline", "verdict"),
    [
        pytest.param("packed-refs.lock", _ENGINE, "dead", id="a-run"),
        pytest.param("packed-refs.lock", _SERVER, "dead", id="a-tool-server"),
        pytest.param("packed-refs.lock", _OTHER, "unknown", id="another-program"),
        pytest.param("index.lock", _ENGINE, "unknown", id="a-run-and-index"),
        pytest.param("config.lock", _SERVER, "unknown", id="a-tool-server-and-config"),
    ],
)
def test_only_ralph_is_ruled_out_and_only_for_the_lock_it_never_takes(
    closed: Path, name: str, cmdline: bytes, verdict: str
) -> None:
    lock = _lock(closed, name)
    _process(closed, "77", cmdline, cwd=closed)

    assert _verdict(closed, lock) == verdict
    assert lock.exists()


def test_a_git_at_work_keeps_the_lock(closed: Path) -> None:
    lock = _lock(closed, "packed-refs.lock")
    _process(closed, "77", _ENGINE, cwd=closed)
    _process(closed, "78", b"/usr/bin/git\x00pack-refs\x00", cwd=lock.parent.parent, readable=True)

    assert _verdict(closed, lock) == "live"


def test_a_process_that_has_the_lock_open_keeps_it(closed: Path) -> None:
    lock = _lock(closed, "packed-refs.lock")
    _process(closed, "77", _ENGINE, cwd=closed)
    _process(closed, "79", _OTHER, cwd=closed, readable=True)
    (closed / "proc/79/fd/3").symlink_to(lock)

    assert _verdict(closed, lock) == "live"


class _Scan(Future[str]):
    def __init__(self, seconds: float) -> None:
        super().__init__()
        self._seconds = seconds

    def result(self, timeout: float | None = None) -> str:
        if timeout is not None and timeout < self._seconds:
            raise TimeoutError
        return "dead"


class _BusyHost:
    seconds = 2.0

    def submit(self, _probe: Callable[[], str]) -> _Scan:
        return _Scan(self.seconds)

    def shutdown(self, **_options: bool) -> None:
        return None


@pytest.mark.parametrize(
    ("name", "age", "seconds", "freed"),
    [
        ("packed-refs.lock", 20.0, 2.0, True),
        ("packed-refs.lock", 20.0, 60.0, False),
        ("packed-refs.lock", 5.0, 0.1, False),
        ("index.lock", 20.0, 2.0, False),
    ],
)
def test_the_check_has_time_on_a_busy_host_and_removes_nothing_without_an_answer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    age: float,
    seconds: float,
    freed: bool,
) -> None:
    host = _BusyHost()
    host.seconds = seconds
    reset_probe_executor()
    monkeypatch.setattr("ralph.git._lock_liveness.ThreadPoolExecutor", lambda **_options: host)
    lock = _lock(tmp_path, name, age)
    (lock.parent / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

    removed = reap_stale_locks(lock.parent)
    reset_probe_executor()

    assert removed == ([lock] if freed else [])
    assert lock.exists() is not freed
