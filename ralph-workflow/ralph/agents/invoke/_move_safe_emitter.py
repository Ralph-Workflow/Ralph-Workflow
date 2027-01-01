from __future__ import annotations

import os
from typing import TYPE_CHECKING

from watchdog.observers.inotify import InotifyEmitter

from ralph.agents.invoke._move_safe_watch_group import MoveSafeWatchGroup, watch_every_directory

if TYPE_CHECKING:
    from collections.abc import Callable

    from watchdog.events import FileSystemEvent
    from watchdog.observers.api import EventQueue, ObservedWatch
    from watchdog.observers.inotify_c import InotifyFD


class MoveSafeEmitter(InotifyEmitter):
    def __init__(
        self,
        event_queue: EventQueue,
        watch: ObservedWatch,
        *,
        timeout: float = 1.0,
        event_filter: list[type[FileSystemEvent]] | None = None,
        inotify_fd: InotifyFD | None = None,
        leaves_out: Callable[[str], bool] = watch_every_directory,
    ) -> None:
        super().__init__(
            event_queue, watch, timeout=timeout, event_filter=event_filter, inotify_fd=inotify_fd
        )
        self._leaves_out = leaves_out

    def on_thread_start(self) -> None:
        self._inotify = MoveSafeWatchGroup(
            self._inotify_fd,
            os.fsencode(self.watch.path),
            is_recursive=self.watch.is_recursive,
            event_mask=self.get_event_mask_from_filter(),
            follow_symlink=self.watch.follow_symlink,
            leaves_out=self._leaves_out,
        )
