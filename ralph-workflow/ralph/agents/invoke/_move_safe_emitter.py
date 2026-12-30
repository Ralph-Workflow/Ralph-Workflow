from __future__ import annotations

import os

from watchdog.observers.inotify import InotifyEmitter

from ralph.agents.invoke._move_safe_watch_group import MoveSafeWatchGroup


class MoveSafeEmitter(InotifyEmitter):
    def on_thread_start(self) -> None:
        self._inotify = MoveSafeWatchGroup(
            self._inotify_fd,
            os.fsencode(self.watch.path),
            is_recursive=self.watch.is_recursive,
            event_mask=self.get_event_mask_from_filter(),
            follow_symlink=self.watch.follow_symlink,
        )
