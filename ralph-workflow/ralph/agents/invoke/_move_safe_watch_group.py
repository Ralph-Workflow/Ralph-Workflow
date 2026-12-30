from __future__ import annotations

from contextlib import suppress

from watchdog.observers.inotify import DirNode, InotifyWatchGroup
from watchdog.observers.inotify_c import WatchDescriptor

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
