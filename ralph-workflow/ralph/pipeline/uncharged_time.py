from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING

from loguru import logger

from ralph.pipeline import checkpoint

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from types import TracebackType

    from ralph.pipeline.state import PipelineState

_RECORD_INTERVAL_SECONDS = 60.0


def _with_later_start(state: PipelineState, seconds: float) -> PipelineState:
    if state.cycle_timebox_active and state.cycle_timebox_started_at_epoch is not None:
        state = state.copy_with(
            cycle_timebox_started_at_epoch=state.cycle_timebox_started_at_epoch + seconds
        )
    if state.dev_timebox_active and state.dev_timebox_started_at_epoch is not None:
        state = state.copy_with(
            dev_timebox_started_at_epoch=state.dev_timebox_started_at_epoch + seconds
        )
    return state


class UnchargedTime:
    def __init__(
        self,
        state: PipelineState | None,
        root: Path,
        *,
        wall_time: Callable[[], float] = time.time,
        wait: Callable[[float], bool] | None = None,
    ) -> None:
        self.state = state
        self._at_entry = state
        self._root = root
        self._wall_time = wall_time
        self._entered_at = 0.0
        self._ended = threading.Event()
        self._wait = wait or self._ended.wait
        self._recorder = threading.Thread(
            target=self._keep_recording, daemon=True, name="uncharged-time"
        )

    def __enter__(self) -> UnchargedTime:
        self._entered_at = self._wall_time()
        self._recorder.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._ended.set()
        self._recorder.join()
        self._record()

    def _keep_recording(self) -> None:
        while not self._wait(_RECORD_INTERVAL_SECONDS):
            self._record()

    def _record(self) -> None:
        if self._at_entry is None:
            return
        later = _with_later_start(self._at_entry, max(0.0, self._wall_time() - self._entered_at))
        if later == self.state:
            return
        self.state = later
        try:
            checkpoint.save(later, checkpoint.run_state_path(self._root))
        except (OSError, RuntimeError, ValueError) as error:
            logger.warning("could not record that policy remediation is not charged: {}", error)


__all__ = ["UnchargedTime"]
