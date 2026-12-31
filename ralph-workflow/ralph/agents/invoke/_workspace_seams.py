from __future__ import annotations

import time
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from fnmatch import fnmatchcase
from functools import lru_cache, partial
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol

from loguru import logger

from ralph._typed_attrs import attr_or_none
from ralph.agents.invoke._workspace_change_coalescer import WorkspaceChangeCoalescer
from ralph.agents.invoke.lost_change_rescan import RESCAN_DELAY_SECONDS, LostChangeRescan
from ralph.agents.invoke.missed_workspace_changes import path_changed_at
from ralph.agents.invoke.watchdog_event_queue import DroppingEventQueue
from ralph.phases._agent_internal_paths import WRITE_STAGING_GLOB
from ralph.workspace._shared_awareness import SharedAwarenessSidecar
from ralph.workspace.awareness import awareness_for_workspace

if TYPE_CHECKING:
    import os

    from ralph.agents.invoke._workspace import WorkspaceMonitor
    from ralph.agents.invoke.watchdog_observer import (
        WatchObserverFactory,
        _WatchObserverProtocol,
    )

_REMEMBERED_DIRECTORIES: Final[int] = 1024

SharedAwarenessSidecarFactory = Callable[[Path], SharedAwarenessSidecar]

SharedAwarenessSidecarRemover = Callable[[Path], None]


class _CrossProcessWatchLockProtocol(Protocol):
    def try_acquire(self, workspace_root: Path) -> str | None: ...

    def claimed_owner_id(self, workspace_root: Path) -> str | None: ...

    def last_released_holder(self, workspace_root: Path) -> str | None: ...

    def release(self, workspace_root: Path, owner_id: str) -> None: ...


@dataclass(frozen=True)
class WorkspaceWatchSeams:
    watch_lock: _CrossProcessWatchLockProtocol | None = None
    observer_factory: WatchObserverFactory | None = None
    sidecar_factory: SharedAwarenessSidecarFactory | None = None
    sidecar_remover: SharedAwarenessSidecarRemover | None = None
    stop_observer_budget_seconds: float | None = None
    observer_restart_sleep: Callable[[float], None] | None = None
    supervise_in_background: bool = True
    watch_count_probe: Callable[[], int | None] | None = None
    wall_clock: Callable[[], float] = time.time
    changed_at: Callable[[os.DirEntry[str]], float] = path_changed_at
    scan_clock: Callable[[], float] = time.monotonic
    rescan_delay_seconds: float = RESCAN_DELAY_SECONDS


class _SharedWorkspaceWatch:
    __slots__ = (
        "__weakref__",
        "cross_process_owner_id",
        "handler",
        "healthy_at",
        "monitors",
        "observer",
        "restarts",
    )

    def __init__(
        self,
        observer: _WatchObserverProtocol,
        handler: object,
        *,
        cross_process_owner_id: str | None = None,
        healthy_at: float,
    ) -> None:
        self.healthy_at = healthy_at
        self.observer = observer
        self.handler = handler
        self.monitors: weakref.WeakSet[WorkspaceMonitor] = weakref.WeakSet()
        self.cross_process_owner_id = cross_process_owner_id
        self.restarts = 0


def shared_workspace_key(workspace: Path) -> str:
    return str(workspace.absolute())


def _is_within_workspace(workspace: Path, src_path: str) -> bool:
    try:
        Path(src_path).resolve(strict=False).relative_to(workspace.resolve(strict=False))
    except ValueError:
        return False
    return True


def make_change_tracker(
    workspace: Path,
    deliver: Callable[[str], None],
    deliver_access: Callable[[str], None] | None = None,
    *,
    ignores_directory: Callable[[str], bool],
    rescan: Callable[[float], bool],
    seams: WorkspaceWatchSeams,
) -> WorkspaceChangeCoalescer:
    is_ignored_directory = lru_cache(maxsize=_REMEMBERED_DIRECTORIES)(ignores_directory)
    lost_changes = LostChangeRescan(
        rescan, seams.wall_clock, seams.scan_clock, delay_seconds=seams.rescan_delay_seconds
    )

    def _is_ignored(path: str, is_directory: bool) -> bool:
        folder, _, name = path.rpartition("/")
        return (
            fnmatchcase(name, WRITE_STAGING_GLOB)
            or is_ignored_directory(folder)
            or (is_directory and is_ignored_directory(path))
        )

    def _on_overflow() -> None:
        _note_lost_events(workspace)
        lost_changes.request()

    return WorkspaceChangeCoalescer(
        deliver=deliver,
        deliver_access=deliver_access,
        is_within=lambda path: _is_within_workspace(workspace, path),
        on_overflow=_on_overflow,
        is_ignored=_is_ignored,
        on_events_lost=partial(_explain_events_lost_once, workspace),
        on_close=lost_changes.close,
    )


def _note_lost_events(workspace: Path) -> None:
    if awareness_for_workspace(workspace).note_unseen_changes("workspace_events_lost"):
        logger.debug("Too many file changes at once in {}: some were not seen", workspace)


def _explain_events_lost(workspace: Path) -> None:
    logger.info(
        "The system reported more file changes in {} than it can pass on, so some reports are "
        "missing. Ralph now looks for the changed files itself. You do not need to do anything.",
        workspace,
    )


_explain_events_lost_once = lru_cache(maxsize=8)(_explain_events_lost)


def bind_observer_queue(
    observer: _WatchObserverProtocol, tracker: WorkspaceChangeCoalescer
) -> None:
    event_queue = attr_or_none(observer, "event_queue")
    if isinstance(event_queue, DroppingEventQueue):
        event_queue.set_ignored(
            lambda item: isinstance(item, tuple) and bool(item) and tracker.ignores(item[0])
        )
        event_queue.set_overflow_callback(tracker.report_loss)
