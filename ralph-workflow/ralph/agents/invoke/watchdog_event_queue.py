from __future__ import annotations

from contextlib import suppress
from queue import Empty, Full, Queue
from typing import TYPE_CHECKING, override

if TYPE_CHECKING:
    from collections.abc import Callable


class DroppingEventQueue(Queue[object]):
    __slots__ = ("_is_ignored", "_on_overflow")

    def __init__(self, maxsize: int) -> None:
        super().__init__(maxsize=maxsize)
        self._on_overflow: Callable[[], None] | None = None
        self._is_ignored: Callable[[object], bool] | None = None

    def set_overflow_callback(self, callback: Callable[[], None]) -> None:
        self._on_overflow = callback

    def set_ignored(self, is_ignored: Callable[[object], bool]) -> None:
        self._is_ignored = is_ignored

    @override
    def put(self, item: object, block: bool = True, timeout: float | None = None) -> None:
        del block, timeout
        if self._is_ignored is not None and self._is_ignored(item):
            return
        try:
            super().put(item, block=False)
        except Full:
            pass
        else:
            return
        try:
            super().get(block=False)
            super().task_done()
        except Empty:
            pass
        with suppress(Full):
            super().put(item, block=False)
        if self._on_overflow is not None:
            self._on_overflow()
