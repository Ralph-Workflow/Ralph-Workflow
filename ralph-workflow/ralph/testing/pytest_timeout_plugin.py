from __future__ import annotations

import contextlib
import os
import sys
import threading
from dataclasses import dataclass
from time import monotonic as _monotonic
from typing import TYPE_CHECKING

import psutil

from ralph.verify_timeout import (
    DEFAULT_SUITE_TIMEOUT_SECONDS,
    SUITE_TIMEOUT_ENV,
    SuiteTimeoutError,
    timeout_seconds_from_env,
)

if TYPE_CHECKING:
    import pytest


_TIMEOUT_EXIT_CODE = 124
_STDERR_FD = 2
_MESSAGE_SECONDS = 1.0
_NAMED_TESTS = 5
_PHASES_OF_A_TEST = ("setup", "call", "teardown")


@dataclass
class _SuiteProgress:
    timeout_seconds: float
    started_at: float
    running: tuple[tuple[str, float], ...] = ()
    finished: int = 0

    def start(self, nodeid: str) -> None:
        self.running = (*self.running, (nodeid, _monotonic()))

    def finish(self, nodeid: str) -> None:
        still_running = tuple(test for test in self.running if test[0] != nodeid)
        self.finished += len(still_running) < len(self.running)
        self.running = still_running

    def describe(self) -> str:
        now = _monotonic()
        tests = self.running
        lines = [
            f"pytest was stopped after {now - self.started_at:.1f} s by the suite limit of "
            f"{self.timeout_seconds:g} s, which includes collection "
            f"(exit code {_TIMEOUT_EXIT_CODE}). Tests finished before: {self.finished}."
        ]
        lines.extend(
            f"Running at the time, for {now - since:.1f} s: {nodeid}"
            for nodeid, since in tests[:_NAMED_TESTS]
        )
        if len(tests) > _NAMED_TESTS:
            lines.append(f"and {len(tests) - _NAMED_TESTS} more tests")
        if not tests:
            lines.append("No test was running at the time.")
        return "\n".join(lines)


@dataclass
class _SuiteWatchdog:
    cancel_event: threading.Event
    thread: threading.Thread
    progress: _SuiteProgress
    stderr_fd: int | None


_ACTIVE_WATCHDOG: list[_SuiteWatchdog] = []


def _is_xdist_worker(config: pytest.Config) -> bool:
    return hasattr(config, "workerinput")


def _uncaptured_stderr() -> int | None:
    try:
        return os.dup(_STDERR_FD)
    except OSError:
        return None


def _write_message(message: str, stderr_fd: int | None) -> None:
    if stderr_fd is not None:
        remaining = message.encode("utf-8", "backslashreplace")
        with contextlib.suppress(OSError):
            while remaining:
                remaining = remaining[os.write(stderr_fd, remaining) :]
    with contextlib.suppress(OSError, ValueError):
        sys.stdout.flush()


def _emit_timeout_message(progress: _SuiteProgress, stderr_fd: int | None) -> None:
    limit_reached = str(SuiteTimeoutError(progress.timeout_seconds)).partition("\n")[0]
    message = f"\n{limit_reached}\n{progress.describe()}\n"
    writer = threading.Thread(
        target=_write_message,
        args=(message, stderr_fd),
        name="ralph-pytest-suite-message",
        daemon=True,
    )
    writer.start()
    writer.join(_MESSAGE_SECONDS)


def _terminate_descendants() -> None:
    try:
        current_process = psutil.Process(os.getpid())
        descendants = current_process.children(recursive=True)
    except (psutil.Error, OSError):
        return

    for descendant in descendants:
        try:
            descendant.terminate()
        except (psutil.Error, OSError):
            continue

    _gone, alive = psutil.wait_procs(descendants, timeout=0.2)
    for descendant in alive:
        try:
            descendant.kill()
        except (psutil.Error, OSError):
            continue
    psutil.wait_procs(alive, timeout=0.2)


def _watchdog_main(
    progress: _SuiteProgress, cancel_event: threading.Event, stderr_fd: int | None
) -> None:
    if cancel_event.wait(progress.timeout_seconds):
        return
    try:
        try:
            _emit_timeout_message(progress, stderr_fd)
        finally:
            _terminate_descendants()
    finally:
        os._exit(_TIMEOUT_EXIT_CODE)


def pytest_sessionstart(session: pytest.Session) -> None:
    config = session.config
    if _is_xdist_worker(config):
        return

    timeout_seconds = timeout_seconds_from_env(SUITE_TIMEOUT_ENV, DEFAULT_SUITE_TIMEOUT_SECONDS)

    progress = _SuiteProgress(timeout_seconds=timeout_seconds, started_at=_monotonic())
    stderr_fd = _uncaptured_stderr()
    cancel_event = threading.Event()
    thread = threading.Thread(
        target=_watchdog_main,
        args=(progress, cancel_event, stderr_fd),
        name="ralph-pytest-suite-watchdog",
        daemon=True,
    )
    _ACTIVE_WATCHDOG.append(
        _SuiteWatchdog(
            cancel_event=cancel_event, thread=thread, progress=progress, stderr_fd=stderr_fd
        )
    )
    thread.start()


def pytest_runtest_logstart(nodeid: str) -> None:
    if _ACTIVE_WATCHDOG:
        _ACTIVE_WATCHDOG[-1].progress.start(nodeid)


def pytest_runtest_logfinish(nodeid: str) -> None:
    if _ACTIVE_WATCHDOG:
        _ACTIVE_WATCHDOG[-1].progress.finish(nodeid)


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if _ACTIVE_WATCHDOG and report.when not in _PHASES_OF_A_TEST:
        _ACTIVE_WATCHDOG[-1].progress.finish(report.nodeid)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    del session, exitstatus
    watchdog = _ACTIVE_WATCHDOG.pop() if _ACTIVE_WATCHDOG else None
    if watchdog is None:
        return
    watchdog.cancel_event.set()
    watchdog.thread.join(timeout=0.1)
    if watchdog.stderr_fd is not None and not watchdog.thread.is_alive():
        with contextlib.suppress(OSError):
            os.close(watchdog.stderr_fd)
