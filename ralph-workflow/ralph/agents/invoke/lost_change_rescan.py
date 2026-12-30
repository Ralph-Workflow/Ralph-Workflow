from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Callable

RESCAN_DELAY_SECONDS: Final[float] = 1.0
LOOK_BACK_SECONDS: Final[float] = 60.0
_REST_PER_DELAY_SECOND: Final[float] = 10.0
_REST_PER_SCAN_SECOND: Final[float] = 9.0


class LostChangeRescan:
    def __init__(
        self,
        scan: Callable[[float], bool],
        wall_clock: Callable[[], float],
        scan_clock: Callable[[], float],
        *,
        delay_seconds: float = RESCAN_DELAY_SECONDS,
    ) -> None:
        self._scan = scan
        self._wall_clock = wall_clock
        self._scan_clock = scan_clock
        self._delay_seconds = delay_seconds
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._lost = False
        self._pacing = False
        self._watched_from = wall_clock()
        self._unseen_from: float | None = None
        self._closed = False

    def request(self) -> None:
        with self._lock:
            self._lost = True
            if not self._pacing and not self._closed:
                self._pacing = True
                self._start_timer_locked(self._delay_seconds)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None

    def _start_timer_locked(self, delay: float) -> None:
        self._timer = threading.Timer(delay, self._scan_if_lost)
        self._timer.daemon = True
        self._timer.start()

    def _scan_if_lost(self) -> None:
        with self._lock:
            self._timer = None
            self._pacing = self._lost and not self._closed
            if not self._pacing:
                return
            self._lost = False
            began = self._wall_clock()
            since = (
                max(self._watched_from, began - LOOK_BACK_SECONDS)
                if self._unseen_from is None
                else self._unseen_from
            )
        started = self._scan_clock()
        complete = False
        try:
            complete = self._scan(since)
        finally:
            rest = max(
                _REST_PER_DELAY_SECOND * self._delay_seconds,
                _REST_PER_SCAN_SECOND * (self._scan_clock() - started),
            )
            with self._lock:
                self._unseen_from = began if complete else since
                if not self._closed:
                    self._start_timer_locked(rest)


__all__ = ["LOOK_BACK_SECONDS", "RESCAN_DELAY_SECONDS", "LostChangeRescan"]
