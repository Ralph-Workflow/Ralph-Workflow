from __future__ import annotations

import os
from contextlib import suppress
from typing import TYPE_CHECKING

from watchdog.observers.inotify import DirNode, InotifyWatchGroup
from watchdog.observers.inotify_c import Mask, WatchDescriptor

from ralph.agents.watch_capacity import watchable_directories

if TYPE_CHECKING:
    from collections.abc import Callable

    from watchdog.observers.inotify_c import InotifyFD

_FORGOTTEN = WatchDescriptor(-1)


def watch_every_directory(_path: str) -> bool:
    return False


class MoveSafeWatchGroup(InotifyWatchGroup):
    def __init__(
        self,
        inotify_fd: InotifyFD,
        path: bytes,
        *,
        event_mask: Mask,
        is_recursive: bool,
        follow_symlink: bool = False,
        leaves_out: Callable[[str], bool] = watch_every_directory,
    ) -> None:
        self._leaves_out = leaves_out
        super().__init__(inotify_fd, path, event_mask, is_recursive, follow_symlink)

    def _add_all_callbacks(self, path: bytes) -> None:
        if path != self.path and self._leaves_out(os.fsdecode(path)):
            return
        if self.follow_symlink or not self.is_recursive:
            super()._add_all_callbacks(path)
            return
        for directory in watchable_directories(os.fsdecode(path), self._leaves_out):
            self._add_callback(os.fsencode(directory))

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
