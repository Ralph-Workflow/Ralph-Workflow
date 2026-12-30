from __future__ import annotations

import os
import shutil
import threading
import time
from contextlib import suppress
from typing import TYPE_CHECKING

import pytest

from ralph.config.models import UnifiedConfig
from ralph.git.lock_recovery import lock_has_no_live_holder, lock_verdicts_of_one_tick
from ralph.pipeline.auto_integrate import (
    auto_integrate_after_commit,
    auto_integrate_on_phase_transition,
)
from ralph.pipeline.auto_integrate_planning import integrate_before_planning
from ralph.pipeline.rebase_state import RebaseState

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_LOCK_AGE_SECONDS = 60.0


def _age(lock: Path, seconds: float) -> None:
    moment = time.time() - seconds
    os.utime(lock, (moment, moment))


def _process(proc: Path, pid: int, *, holds: Path | None, readable: bool = True) -> Path:
    entry = proc / str(pid)
    entry.mkdir(parents=True)
    if readable:
        (entry / "fd").mkdir()
        if holds is not None:
            (entry / "fd" / "3").symlink_to(holds)
    else:
        (entry / "fd").symlink_to(entry / "fd")
    (entry / "comm").write_text("python3\n", encoding="utf-8")
    (entry / "cmdline").write_bytes(b"/usr/bin/python3\x00")
    uid = os.getuid()
    (entry / "status").write_text(f"State:\tS\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
    return entry


class _Host:
    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch, *, readable: bool) -> None:
        self.git_dir = root / ".git"
        self.git_dir.mkdir()
        self.lock = self.git_dir / "index.lock"
        self.lock.write_text("held", encoding="utf-8")
        _age(self.lock, _LOCK_AGE_SECONDS)
        self.proc = root / "proc"
        _process(self.proc, 7, holds=None)
        self.holder = _process(self.proc, 42, holds=self.lock, readable=readable)
        self.listings = 0
        scandir = os.scandir

        def counted(path: int | str | Path) -> object:
            if str(path) == str(self.proc):
                self.listings += 1
            return scandir(path)

        monkeypatch.setattr(os, "scandir", counted)
        self.verdict()
        self.listings_of_one_scan = self.listings
        self.listings = 0

    @property
    def scans(self) -> float:
        return self.listings / self.listings_of_one_scan

    def verdict(self, *, timeout_s: float = 0.5) -> str:
        return lock_has_no_live_holder(
            self.lock, self.git_dir, proc_root=self.proc, probe_timeout_s=timeout_s
        )


@pytest.fixture(params=[True, False], ids=["live holder", "holder that cannot be inspected"])
def host(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[_Host, str]:
    readable = bool(request.param)
    return _Host(tmp_path, monkeypatch, readable=readable), "live" if readable else "unknown"


def test_many_probes_of_one_tick_scan_the_processes_once(host: tuple[_Host, str]) -> None:
    machine, expected = host

    with lock_verdicts_of_one_tick():
        verdicts = {machine.verdict() for _ in range(20)}

    assert verdicts == {expected}
    assert machine.scans == 1


def test_every_tick_scans_again_and_an_inner_tick_belongs_to_the_outer(
    host: tuple[_Host, str],
) -> None:
    machine, _expected = host

    for _ in range(2):
        with lock_verdicts_of_one_tick():
            machine.verdict()
            with lock_verdicts_of_one_tick():
                machine.verdict()
            machine.verdict()
    assert machine.scans == 2

    machine.verdict()
    machine.verdict()
    assert machine.scans == 4


def test_a_holder_that_ends_is_noticed_by_the_next_probe_of_the_same_tick(
    host: tuple[_Host, str],
) -> None:
    machine, expected = host

    with lock_verdicts_of_one_tick():
        assert machine.verdict() == expected
        shutil.rmtree(machine.holder)
        assert machine.verdict() == "dead"


def test_one_of_two_uninspectable_processes_that_ends_does_not_cause_a_new_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = _Host(tmp_path, monkeypatch, readable=False)
    other = _process(machine.proc, 43, holds=None, readable=False)

    with lock_verdicts_of_one_tick():
        for ended in (None, other):
            if ended is not None:
                shutil.rmtree(ended)
            assert machine.verdict() == "unknown"
        assert machine.scans == 1
        shutil.rmtree(machine.holder)
        assert machine.verdict() == "dead"


class _HangingFile:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._answer = path.with_name("answer")
        self._pipe = path.with_name("pipe")
        os.mkfifo(self._pipe)
        path.rename(self._answer)
        path.symlink_to(self._pipe)

    def answer(self) -> None:
        self._path.unlink()
        self._path.symlink_to(self._answer)
        with suppress(OSError):
            os.close(os.open(self._pipe, os.O_WRONLY | os.O_NONBLOCK))


def test_a_holder_whose_files_hang_is_unknown_after_the_time_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = _Host(tmp_path, monkeypatch, readable=True)

    with lock_verdicts_of_one_tick():
        assert machine.verdict() == "live"
        hanging = _HangingFile(machine.holder / "status")
        rescue = threading.Timer(1.0, hanging.answer)
        rescue.start()
        within_the_limit = machine.verdict(timeout_s=0.05)
        rescued = rescue.finished.is_set()
        rescue.cancel()
        if not rescued:
            hanging.answer()

        assert within_the_limit == "unknown"
        assert machine.verdict() == "live"
        assert machine.scans == 1


class _EndOfProbeError(Exception):
    pass


class _ProbingScope:
    def __init__(self, machine: _Host) -> None:
        self._machine = machine

    @property
    def root(self) -> Path:
        self._machine.verdict()
        self._machine.verdict()
        raise _EndOfProbeError


@pytest.mark.parametrize(
    "attempt",
    [integrate_before_planning, auto_integrate_after_commit, auto_integrate_on_phase_transition],
)
def test_every_integration_attempt_is_one_tick(
    host: tuple[_Host, str], attempt: Callable[..., object]
) -> None:
    machine, _expected = host

    with pytest.raises(_EndOfProbeError):
        attempt(UnifiedConfig(), _ProbingScope(machine), RebaseState())

    assert machine.scans == 1


def _new_time(lock: Path) -> None:
    _age(lock, _LOCK_AGE_SECONDS - 5)


def _new_content(lock: Path) -> None:
    stamp = lock.stat().st_mtime_ns
    lock.write_text("next", encoding="utf-8")
    os.utime(lock, ns=(stamp, stamp))


def _new_file(lock: Path) -> None:
    stamp = lock.stat().st_mtime_ns
    other = lock.with_name("other")
    other.write_text("held", encoding="utf-8")
    os.utime(other, ns=(stamp, stamp))
    other.replace(lock)


@pytest.mark.parametrize("change", [_new_time, _new_content, _new_file])
def test_a_changed_lock_is_probed_again(
    host: tuple[_Host, str], change: Callable[[Path], None]
) -> None:
    machine, expected = host

    with lock_verdicts_of_one_tick():
        machine.verdict()
        change(machine.lock)
        assert machine.verdict() == expected

    assert machine.scans == 2


def test_a_lock_that_outlives_every_holder_limit_is_dead_within_the_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = _Host(tmp_path, monkeypatch, readable=False)
    now = time.time()

    with lock_verdicts_of_one_tick():
        assert machine.verdict() == "unknown"
        monkeypatch.setattr(time, "time", lambda: now + 4000.0)
        assert machine.verdict() == "dead"
