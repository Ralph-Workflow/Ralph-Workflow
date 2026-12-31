from __future__ import annotations

import dataclasses
import time
from contextlib import contextmanager
from typing import TYPE_CHECKING, Final

from ralph.display.fault_log import LogDisplayFaults
from ralph.display.parallel_display import emit_activity_line
from ralph.mcp.tools.workspace._media_capture import MediaCaptureError
from ralph.pipeline.status_bar_authority import operation_status, status_bar_authority

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

STATUS_LABEL: Final = "Taking Pictures"


@contextmanager
def capture_progress(
    display: object, *, when: str, total: int, clock: Callable[[], float] = time.monotonic
) -> Iterator[None]:
    started = clock()
    taken: int | None = None
    ending = "stopped"
    _say(display, f"taking {total} '{when}' pictures...")
    try:
        with operation_status(display) as operation:
            authority = status_bar_authority(display)
            shown = None if authority is None else authority.shown_model()
            if operation is not None and shown is not None:
                operation.show(
                    dataclasses.replace(shown, phase_label=STATUS_LABEL, agent_name=None)
                )
            yield
        taken = total
    except MediaCaptureError as exc:
        taken = 0 if exc.finished is None else len(exc.finished.cells)
        raise
    except Exception:
        ending = "ended with an error"
        raise
    finally:
        seconds = f"{clock() - started:.0f} s"
        if taken is None:
            _say(display, f"taking the '{when}' pictures {ending} after {seconds}")
        else:
            _say(display, f"{taken} of {total} '{when}' pictures in {seconds}")


def _say(display: object, line: str) -> None:
    with LogDisplayFaults():
        emit_activity_line(display, None, line)
