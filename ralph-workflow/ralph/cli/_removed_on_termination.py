from __future__ import annotations

import signal
import threading
from contextlib import contextmanager
from typing import TYPE_CHECKING, Final

from ralph.agents.invoke.agent_temp_dir import private_agent_tmpdir, remove_private_tmpdir

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path
    from types import FrameType

_TERMINATION_SIGNALS: Final = (signal.SIGTERM, signal.SIGHUP)


@contextmanager
def tmpdir_removed_on_termination() -> Iterator[Path]:
    with private_agent_tmpdir() as directory:
        on_main_thread = threading.current_thread() is threading.main_thread()
        handled = {
            signum: current
            for signum in _TERMINATION_SIGNALS
            if on_main_thread
            and (current := signal.getsignal(signum)) is not None
            and current is not signal.SIG_IGN
        }

        def remove_then_terminate(signum: int, frame: FrameType | None) -> None:
            remove_private_tmpdir(directory)
            previous = handled[signal.Signals(signum)]
            if callable(previous):
                previous(signum, frame)
                return
            signal.signal(signum, signal.SIG_DFL)
            signal.raise_signal(signum)

        for signum in handled:
            signal.signal(signum, remove_then_terminate)
        try:
            yield directory
        finally:
            for signum, previous in handled.items():
                signal.signal(signum, previous)


__all__ = ["tmpdir_removed_on_termination"]
