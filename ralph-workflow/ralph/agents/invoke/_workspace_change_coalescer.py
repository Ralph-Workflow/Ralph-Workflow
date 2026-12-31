from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from ralph._typed_attrs import attr_or_none
from ralph.agents.invoke._has_dest_path import _HasDestPath
from ralph.agents.invoke._has_src_path import _HasSrcPath

if TYPE_CHECKING:
    from collections.abc import Callable


@runtime_checkable
class _HasEventType(Protocol):
    event_type: str


CHANGE_DRAIN_INTERVAL_SECONDS = 0.1

MAX_PENDING_CHANGES = 4096

CLOSE_DRAIN_WAIT_SECONDS = 5.0

EVENTS_LOST_EVENT_TYPE = "events_lost"

ACCESS_ONLY_EVENT_TYPES: frozenset[str] = frozenset({"opened", "closed_no_write"})


class WorkspaceChangeCoalescer:
    __slots__ = (
        "__weakref__",
        "_closed",
        "_deliver",
        "_deliver_access",
        "_drain_finished",
        "_draining",
        "_is_ignored",
        "_is_within",
        "_lock",
        "_max_pending",
        "_on_close",
        "_on_events_lost",
        "_on_overflow",
        "_overflowed",
        "_pending",
        "_timer",
    )

    def __init__(
        self,
        deliver: Callable[[str], None],
        is_within: Callable[[str], bool],
        on_overflow: Callable[[], None],
        *,
        max_pending: int = MAX_PENDING_CHANGES,
        deliver_access: Callable[[str], None] | None = None,
        is_ignored: Callable[[str, bool], bool] | None = None,
        on_events_lost: Callable[[], None] | None = None,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        self._deliver = deliver
        self._deliver_access = deliver_access
        self._is_ignored = is_ignored
        self._is_within = is_within
        self._on_overflow = on_overflow
        self._on_events_lost = on_events_lost
        self._on_close = on_close
        self._max_pending = max_pending
        self._lock = threading.Lock()
        self._pending: dict[tuple[str, str | None], bool] = {}
        self._overflowed = False
        self._timer: threading.Timer | None = None
        self._draining = False
        self._drain_finished = threading.Event()
        self._drain_finished.set()
        self._closed = False

    def _schedule_drain_locked(self) -> None:
        self._timer = threading.Timer(CHANGE_DRAIN_INTERVAL_SECONDS, self.flush)
        self._timer.daemon = True
        self._timer.start()

    def dispatch(self, event: object) -> None:
        self.on_any_event(event)

    def on_any_event(self, event: object) -> None:
        if not isinstance(event, _HasSrcPath):
            return
        dest_path = event.dest_path if isinstance(event, _HasDestPath) else None
        event_type = event.event_type if isinstance(event, _HasEventType) else None
        mutating = event_type not in ACCESS_ONLY_EVENT_TYPES
        lost = event_type == EVENTS_LOST_EVENT_TYPE
        if self.ignores(event):
            return
        if lost and self._on_events_lost is not None:
            self._on_events_lost()
        with self._lock:
            if self._closed:
                return
            change = (event.src_path, dest_path)
            if lost:
                self._overflowed = True
            elif change in self._pending or len(self._pending) < self._max_pending:
                self._pending[change] = self._pending.get(change, False) or mutating
            else:
                self._overflowed = True
            if self._timer is None and not self._draining:
                self._schedule_drain_locked()

    def ignores(self, event: object) -> bool:
        if self._is_ignored is None or not isinstance(event, _HasSrcPath):
            return False
        if isinstance(event, _HasEventType) and event.event_type == EVENTS_LOST_EVENT_TYPE:
            return False
        is_directory = attr_or_none(event, "is_directory") is True
        if not self._is_ignored(event.src_path, is_directory):
            return False
        dest_path = event.dest_path if isinstance(event, _HasDestPath) else None
        return not dest_path or self._is_ignored(dest_path, is_directory)

    def _is_hidden(self, path: str, *, is_directory: bool = False) -> bool:
        return self._is_ignored is not None and self._is_ignored(path, is_directory)

    def report_loss(self) -> None:
        self._on_overflow()

    def flush(self) -> None:
        with self._lock:
            if self._closed or self._draining:
                return
            self._timer = None
            self._draining = True
            self._drain_finished.clear()
            changes = list(self._pending.items())
            self._pending.clear()
            overflowed, self._overflowed = self._overflowed, False
        try:
            if overflowed:
                self._on_overflow()
            for (src_path, dest_path), mutating in changes:
                if self._is_closed():
                    break
                deliver = (
                    self._deliver
                    if mutating or self._deliver_access is None
                    else self._deliver_access
                )
                for path in (src_path, dest_path):
                    if path and self._is_within(path) and not self._is_hidden(path):
                        deliver(path)
        finally:
            with self._lock:
                self._draining = False
                self._drain_finished.set()
                has_news = bool(self._pending) or self._overflowed
                if has_news and not self._closed and self._timer is None:
                    self._schedule_drain_locked()

    def _is_closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        if self._on_close is not None:
            self._on_close()
        with self._lock:
            self._closed = True
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self._pending.clear()
        self._drain_finished.wait(CLOSE_DRAIN_WAIT_SECONDS)
