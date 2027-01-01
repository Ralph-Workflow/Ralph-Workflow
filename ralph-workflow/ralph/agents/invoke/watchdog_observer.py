from __future__ import annotations

import importlib
import logging
import platform
from collections.abc import Callable, Iterable
from functools import lru_cache
from typing import TYPE_CHECKING, Protocol, cast, runtime_checkable

from loguru import logger

from ralph._typed_attrs import attr_or_none
from ralph.agents.invoke.watchdog_event_queue import DroppingEventQueue

if TYPE_CHECKING:
    from queue import Queue

MAX_WATCHDOG_EVENT_QUEUE = 4096


class _WatchObserverProtocol(Protocol):
    def schedule(self, event_handler: object, path: str, **kwargs: object) -> None: ...

    def start(self) -> None: ...

    def stop(self) -> None: ...

    def join(self, timeout: float | None = None) -> None: ...


class ObserverProtocol(Protocol):
    _event_queue: Queue[object]

    @property
    def event_queue(self) -> Queue[object]: ...
    def schedule(self, event_handler: object, path: str, **kwargs: object) -> None: ...
    def start(self) -> None: ...
    def stop(self) -> None: ...
    def join(self, timeout: float | None = None) -> None: ...


WatchObserverFactory = Callable[[], _WatchObserverProtocol | None]


class _WatchdogObserversModule(Protocol):
    Observer: Callable[[], ObserverProtocol]


class _MoveSafeObserverModule(Protocol):
    InotifyWatchGroup: type
    observer_class_for: Callable[[type], Callable[[], ObserverProtocol]]


def _load_move_safe_observer_class() -> Callable[[], ObserverProtocol] | None:
    if platform.system() != "Linux":
        return None
    try:
        module = cast(
            "_MoveSafeObserverModule",
            importlib.import_module("ralph.agents.invoke.move_safe_observer"),
        )
    except ImportError as exc:
        logger.warning(
            "The installed watchdog library cannot follow moved directories; using its own "
            "observer: {}",
            exc,
        )
        return None
    return module.observer_class_for(module.InotifyWatchGroup)


_move_safe_observer_class = lru_cache(maxsize=1)(_load_move_safe_observer_class)


def can_leave_folders_out() -> bool:
    return hasattr(_move_safe_observer_class(), "leave_out")


def _is_not_an_overflow_line(record: logging.LogRecord) -> bool:
    return not record.getMessage().startswith("Inotify queue overflowed")


def _leave_overflow_reports_to_ralph() -> None:
    for name in ("watchdog.observers.inotify", "watchdog.observers.inotify_c"):
        logging.getLogger(name).addFilter(_is_not_an_overflow_line)


def create_watchdog_observer() -> ObserverProtocol | None:
    try:
        observers_module = cast(
            "_WatchdogObserversModule", importlib.import_module("watchdog.observers")
        )
    except ImportError:
        return None
    observer = (_move_safe_observer_class() or observers_module.Observer)()
    _leave_overflow_reports_to_ralph()
    observer._event_queue = DroppingEventQueue(MAX_WATCHDOG_EVENT_QUEUE)
    return observer


MAX_OBSERVER_RESTARTS = 5
OBSERVER_RESTART_BASE_SECONDS = 0.5
OBSERVER_RESTART_MAX_SECONDS = 30.0

OBSERVER_HEALTH_INTERVAL_SECONDS = 0.5


def observer_restart_delay_seconds(restarts: int) -> float:
    return min(OBSERVER_RESTART_BASE_SECONDS * float(1 << restarts), OBSERVER_RESTART_MAX_SECONDS)


@runtime_checkable
class _LiveThread(Protocol):
    def is_alive(self) -> bool: ...


def observer_threads(observer: object) -> tuple[_LiveThread, ...]:
    threads: list[_LiveThread] = []
    if isinstance(observer, _LiveThread):
        threads.append(observer)
    reader = attr_or_none(observer, "_inotify_fd")
    if isinstance(reader, _LiveThread):
        threads.append(reader)
    emitters = attr_or_none(observer, "emitters")
    if isinstance(emitters, (set, frozenset, list, tuple)):
        threads.extend(
            emitter
            for emitter in cast("Iterable[object]", emitters)
            if isinstance(emitter, _LiveThread)
        )
    return tuple(threads)


def observer_has_dead_thread(observer: object) -> bool:
    return any(not thread.is_alive() for thread in observer_threads(observer))
