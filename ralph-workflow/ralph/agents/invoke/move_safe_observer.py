from __future__ import annotations

import inspect
import os
from contextlib import suppress
from functools import lru_cache
from typing import TYPE_CHECKING

from loguru import logger
from watchdog.observers.inotify import (
    DirNode,
    InotifyEmitter,
    InotifyObserver,
    InotifyWatchGroup,
)
from watchdog.observers.inotify_c import InotifyFD, WatchDescriptor

from ralph._typed_attrs import attr_or_none

if TYPE_CHECKING:
    from collections.abc import Iterator

_FORGOTTEN = WatchDescriptor(-1)


class MoveSafeWatchGroup(InotifyWatchGroup):
    def _add_callback(self, path: bytes) -> None:
        if self._find_node_by_path(path) is None:
            self._release_registration_under_old_path(path)
        super()._add_callback(path)

    def _release_registration_under_old_path(self, path: bytes) -> None:
        reader = self._inotify_fd
        with suppress(OSError), reader._lock:
            reader._get_or_create_watch(path, self.event_mask).callbacks.pop(self._id, None)

    def _insert_node(self, path: bytes, wd: WatchDescriptor) -> DirNode | None:
        previous = self._nodes_by_wd.get(wd)
        node = super()._insert_node(path, wd)
        if previous is not None and node is not None and previous is not node:
            self._forget_old_path(previous)
        return node

    def _forget_old_path(self, node: DirNode) -> None:
        if node is self._root:
            return
        node.wd = _FORGOTTEN
        if node.parent is not None and node.parent.children.get(node.name) is node:
            node.parent.children.pop(node.name)


class MoveSafeEmitter(InotifyEmitter):
    def on_thread_start(self) -> None:
        self._inotify = MoveSafeWatchGroup(
            self._inotify_fd,
            os.fsencode(self.watch.path),
            is_recursive=self.watch.is_recursive,
            event_mask=self.get_event_mask_from_filter(),
            follow_symlink=self.watch.follow_symlink,
        )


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
