from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

RESCAN_BUDGET_SECONDS: Final[float] = 10.0
UNDELIVERED_EVENT_SECONDS: Final[float] = 1.0
MAX_MISSED_CHANGES: Final[int] = 4096


@dataclass(frozen=True)
class MissedWorkspaceChanges:
    paths: tuple[str, ...]
    complete: bool


def path_changed_at(entry: os.DirEntry[str]) -> float:
    return entry.stat(follow_symlinks=False).st_ctime


def find_missed_changes(
    workspace: Path,
    since: float,
    *,
    ignores_tree: Callable[[str], bool],
    counts: Callable[[str], bool] = lambda _path: True,
    changed_at: Callable[[os.DirEntry[str]], float] = path_changed_at,
    now: Callable[[], float] = time.monotonic,
) -> MissedWorkspaceChanges:
    deadline = now() + RESCAN_BUDGET_SECONDS
    changed: list[str] = []
    directories = [str(workspace)]
    while directories:
        if now() >= deadline or len(changed) >= MAX_MISSED_CHANGES:
            return MissedWorkspaceChanges(tuple(changed[:MAX_MISSED_CHANGES]), complete=False)
        try:
            entries = os.scandir(directories.pop())
        except OSError:
            continue
        with entries:
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if not ignores_tree(entry.path):
                            directories.append(entry.path)
                    elif changed_at(entry) >= since - UNDELIVERED_EVENT_SECONDS and counts(
                        entry.path
                    ):
                        changed.append(entry.path)
                except OSError:
                    continue
    return MissedWorkspaceChanges(tuple(changed), complete=True)


__all__ = [
    "MAX_MISSED_CHANGES",
    "RESCAN_BUDGET_SECONDS",
    "UNDELIVERED_EVENT_SECONDS",
    "MissedWorkspaceChanges",
    "find_missed_changes",
    "path_changed_at",
]
