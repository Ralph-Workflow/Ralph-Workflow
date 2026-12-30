from __future__ import annotations

import signal
import threading
import uuid
from contextlib import contextmanager, suppress
from typing import TYPE_CHECKING, Final, NoReturn

from ralph.process.session_orphan_reaper import boot_ticks_now, reap_marked_processes

if TYPE_CHECKING:
    from collections.abc import Iterator
    from contextlib import AbstractContextManager
    from types import FrameType

__all__ = ["RunProcesses", "run_processes", "termination_signals_ignored"]

_TERMINATION_SIGNALS: Final = (signal.SIGTERM, signal.SIGHUP)
_MAX_PASSES: Final = 3


def _exit_on_signal(signum: int, _frame: FrameType | None) -> NoReturn:
    raise SystemExit(128 + signum)


@contextmanager
def _signals_handled_by(
    signums: tuple[signal.Signals, ...],
    handler: signal.Handlers | None,
) -> Iterator[None]:
    previous = {}
    if threading.current_thread() is threading.main_thread():
        for signum in signums:
            current = signal.getsignal(signum)
            if current is None or (handler is None and current is not signal.SIG_DFL):
                continue
            previous[signum] = current
            signal.signal(signum, _exit_on_signal if handler is None else handler)
    try:
        yield
    finally:
        for signum, original in previous.items():
            signal.signal(signum, original)


def termination_signals_ignored() -> AbstractContextManager[None]:
    return _signals_handled_by((signal.SIGINT, *_TERMINATION_SIGNALS), signal.SIG_IGN)


class RunProcesses:
    def __init__(self) -> None:
        self._marker = f"RALPH_TEST_RUN_{uuid.uuid4().hex}"
        opened_at = boot_ticks_now()
        self._started_after = None if opened_at is None else opened_at - 1

    @property
    def env(self) -> dict[str, str]:
        return {self._marker: "1"}

    def end(self) -> None:
        with (
            termination_signals_ignored(),
            suppress(OSError, RuntimeError, ValueError),
        ):
            for _pass in range(_MAX_PASSES):
                if not reap_marked_processes(self._marker, started_after_ticks=self._started_after):
                    return


@contextmanager
def run_processes() -> Iterator[RunProcesses]:
    processes = RunProcesses()
    with _signals_handled_by(_TERMINATION_SIGNALS, None):
        try:
            yield processes
        finally:
            processes.end()
