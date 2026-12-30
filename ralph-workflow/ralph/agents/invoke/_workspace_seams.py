from __future__ import annotations

import time
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from loguru import logger

from ralph._typed_attrs import attr_or_none
from ralph.agents.invoke._workspace_change_coalescer import WorkspaceChangeCoalescer
from ralph.agents.invoke.missed_workspace_changes import path_changed_at
from ralph.agents.invoke.watchdog_event_queue import DroppingEventQueue
from ralph.workspace._shared_awareness import SharedAwarenessSidecar
from ralph.workspace.awareness import awareness_for_workspace

if TYPE_CHECKING:
    import os

    from ralph.agents.invoke._workspace import WorkspaceMonitor
    from ralph.agents.invoke.watchdog_observer import (
        WatchObserverFactory,
        _WatchObserverProtocol,
    )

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
) -> WorkspaceChangeCoalescer:
    return WorkspaceChangeCoalescer(
        deliver=deliver,
        deliver_access=deliver_access,
        is_within=lambda path: _is_within_workspace(workspace, path),
        on_overflow=partial(_note_lost_events, workspace),
    )


def _note_lost_events(workspace: Path) -> None:
    if awareness_for_workspace(workspace).note_unseen_changes("workspace_events_lost"):
        logger.warning(
            "Too many file changes at once in {}: some were missed, so the index stays stale "
            "until its next refresh",
            workspace,
        )


def bind_observer_overflow(observer: _WatchObserverProtocol, workspace: Path) -> None:
    event_queue = attr_or_none(observer, "event_queue")
    if isinstance(event_queue, DroppingEventQueue):
        event_queue.set_overflow_callback(partial(_note_lost_events, workspace))
