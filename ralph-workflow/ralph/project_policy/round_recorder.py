from __future__ import annotations

import threading
from typing import TYPE_CHECKING

from loguru import logger

if TYPE_CHECKING:
    from collections.abc import Callable


class RoundRecorder:
    def __init__(self, record: Callable[[], None], interval_seconds: float) -> None:
        self._record = record
        self._interval = interval_seconds
        self._closing = threading.Event()
        self._thread: threading.Thread | None = None

    def open(self) -> None:
        self.close()
        self._closing.clear()
        self._thread = threading.Thread(
            target=self._keep_recording, name="ralph-policy-round-recorder", daemon=True
        )
        self._thread.start()

    def close(self) -> None:
        thread, self._thread = self._thread, None
        if thread is None:
            return
        self._closing.set()
        thread.join()
        self._record()

    def _keep_recording(self) -> None:
        while not self._closing.wait(self._interval):
            try:
                self._record()
            except (OSError, RuntimeError, ValueError) as exc:
                logger.debug("could not record the running policy round: {}", exc)


__all__ = ["RoundRecorder"]
