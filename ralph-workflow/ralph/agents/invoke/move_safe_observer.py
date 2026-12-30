from __future__ import annotations

import inspect
from functools import lru_cache
from typing import TYPE_CHECKING

from loguru import logger
from watchdog.observers.inotify import (
    DirNode,
    InotifyEmitter,
    InotifyObserver,
    InotifyWatchGroup,
)
from watchdog.observers.inotify_c import InotifyFD

from ralph._typed_attrs import attr_or_none
from ralph.agents.invoke._move_safe_emitter import MoveSafeEmitter
from ralph.agents.invoke._move_safe_watch_group import MoveSafeWatchGroup

if TYPE_CHECKING:
    from collections.abc import Iterator


class Observer(InotifyObserver):
    def __init__(self) -> None:
        super().__init__()
        self._emitter_class = MoveSafeEmitter


def _replaced_internals(
    watch_group: type[InotifyWatchGroup],
) -> Iterator[tuple[type, str, tuple[str, ...]]]:
    yield watch_group, "_find_node_by_path", ("self", "path")
    yield watch_group, "_add_callback", ("self", "path")
    yield watch_group, "_insert_node", ("self", "path", "wd")
    yield (
        watch_group,
        "__init__",
        ("self", "_inotify_fd", "path", "event_mask", "is_recursive", "follow_symlink"),
    )
    yield InotifyFD, "_get_or_create_watch", ("self", "path", "mask")
    yield InotifyEmitter, "on_thread_start", ("self",)
    yield DirNode, "__init__", ("self", "name", "wd", "parent")


def _changed_internal(watch_group: type[InotifyWatchGroup]) -> str | None:
    for owner, name, parameters in _replaced_internals(watch_group):
        method = attr_or_none(owner, name)
        if not callable(method) or tuple(inspect.signature(method).parameters) != parameters:
            return f"{owner.__name__}.{name}"
    if attr_or_none(InotifyObserver(), "_emitter_class") is not InotifyEmitter:
        return "InotifyObserver._emitter_class"
    return None


def _choose_observer_class(watch_group: type[InotifyWatchGroup]) -> type[InotifyObserver]:
    changed = _changed_internal(watch_group)
    if changed is None:
        return Observer
    logger.warning(
        "The installed watchdog library has a different {}; using its own observer, so edits in "
        "a directory that was moved can be missed",
        changed,
    )
    return InotifyObserver


observer_class_for = lru_cache(maxsize=8)(_choose_observer_class)


__all__ = ["MoveSafeEmitter", "MoveSafeWatchGroup", "Observer", "observer_class_for"]
