from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pytest

if sys.platform != "linux":
    pytest.skip("inotify exists only on Linux", allow_module_level=True)

from loguru import logger

from ralph.agents import watch_capacity
from ralph.agents.invoke import WorkspaceMonitor
from ralph.agents.watch_refusal import (
    COUNT_TOOK_TOO_LONG,
    HOST_LIMIT_NEARLY_REACHED,
    TOO_MANY_FOLDERS,
)
from ralph.diagnostics.workspace_health import collect_workspace_health
from ralph.mcp.server import clear_host_contention_signals, pop_recent_host_contention_signals
from ralph.workspace import CrossProcessWatchLock
from ralph.workspace.awareness import awareness_for_workspace, release_workspace_awareness

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from ralph.agents.watch_capacity import DirectoryCounter

_LIMIT = 10
_HOST = 1_000_000


@pytest.fixture
def warnings() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(lambda line: lines.append(str(line)), level="WARNING", format="{message}")
    yield lines
    logger.remove(sink)


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setattr(watch_capacity, "PROCESS_WATCH_BUDGET", _LIMIT)
    clear_host_contention_signals()
    yield tmp_path
    clear_host_contention_signals()
    release_workspace_awareness(tmp_path)


def _fill(root: Path, name: str, folders: int) -> None:
    for number in range(folders):
        (root / name / f"d{number}").mkdir(parents=True)


def _counter(folders: int) -> DirectoryCounter:
    def count(_workspace: Path, *, cap: int) -> int | None:
        return None if folders >= cap else folders

    return count


@pytest.mark.parametrize(
    ("folders", "already_watched", "cause"),
    [
        (_LIMIT + 1, 0, TOO_MANY_FOLDERS),
        (_LIMIT, _HOST - _LIMIT, HOST_LIMIT_NEARLY_REACHED),
        (_LIMIT, 0, None),
        (_LIMIT + 1, _HOST, TOO_MANY_FOLDERS),
    ],
)
def test_the_limit_that_was_reached_is_the_reason(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    folders: int,
    already_watched: int,
    cause: str | None,
) -> None:
    monkeypatch.setattr(watch_capacity, "PROCESS_WATCH_BUDGET", _LIMIT)

    refusal = watch_capacity.refusal_to_watch(tmp_path, _HOST, _counter(folders), already_watched)

    assert (refusal.cause if refusal is not None else None) == cause


def test_a_count_without_time_left_says_that_it_took_too_long(tmp_path: Path) -> None:
    refusal = watch_capacity.refusal_to_watch(tmp_path, _HOST, None, 0, budget_seconds=0.0)

    assert refusal is not None
    assert refusal.cause == COUNT_TOOK_TOO_LONG
    assert "took too long" in refusal.explain()


def test_the_user_is_told_once_what_it_means_and_which_folder_is_large(
    workspace: Path, warnings: list[str]
) -> None:
    _fill(workspace, "app", 2)
    _fill(workspace, "generated", _LIMIT)

    for _ in range(3):
        WorkspaceMonitor(workspace, host_budget=_HOST, live_watch_total=0).start()

    [line] = [line for line in warnings if "is not watching" in line]
    assert str(workspace) in line
    assert f"more than {_LIMIT} folders" in line
    assert "a silent agent may be stopped sooner" in line
    assert "The largest folder it found is generated" in line
    assert awareness_for_workspace(workspace).snapshot()["cause"] == TOO_MANY_FOLDERS


@pytest.mark.parametrize(
    ("folders", "already_watched", "signals"),
    [(_LIMIT + 1, 0, 0), (_LIMIT, _HOST, 1), (_LIMIT + 1, _HOST, 0)],
    ids=["large project", "full computer", "both"],
)
def test_only_a_full_computer_counts_as_host_contention(
    workspace: Path, folders: int, already_watched: int, signals: int
) -> None:
    monitor = WorkspaceMonitor(
        workspace,
        host_budget=_HOST,
        directory_counter=_counter(folders),
        live_watch_total=already_watched,
    )

    monitor.start()

    assert monitor.awareness_status["mode"] == "live_fallback"
    assert len(pop_recent_host_contention_signals(60.0)) == signals


def test_the_health_report_gives_the_same_reason(workspace: Path) -> None:
    _fill(workspace, "generated", _LIMIT)

    capacity = collect_workspace_health(workspace)["watch_capacity"]

    assert isinstance(capacity, dict)
    assert capacity["mode"] == "live_fallback"
    assert capacity["cause"] == TOO_MANY_FOLDERS
    assert "generated" in capacity["safe_next_action"]


def test_a_computer_limit_below_the_project_limit_is_the_reason(tmp_path: Path) -> None:
    refusal = watch_capacity.refusal_to_watch(tmp_path, _LIMIT, _counter(_LIMIT + 1), 0)

    assert refusal is not None
    assert refusal.cause == HOST_LIMIT_NEARLY_REACHED


def test_a_project_that_a_run_is_watching_is_not_reported_as_refused(workspace: Path) -> None:
    _fill(workspace, "generated", _LIMIT)

    assert CrossProcessWatchLock.try_acquire(workspace) is None
    try:
        watched = collect_workspace_health(workspace)["watch_capacity"]
    finally:
        CrossProcessWatchLock.release(
            workspace, CrossProcessWatchLock.claimed_owner_id(workspace) or ""
        )
    unwatched = collect_workspace_health(workspace)["watch_capacity"]

    assert isinstance(watched, dict)
    assert isinstance(unwatched, dict)
    assert watched["cause"] is None
    assert unwatched["cause"] == TOO_MANY_FOLDERS


def test_only_the_lock_of_this_project_and_its_holder_counts(tmp_path: Path) -> None:
    lock = tmp_path / ".agent" / ".watchdog.lock"
    lock.parent.mkdir()
    lock.write_text("4711:1", encoding="utf-8")
    inode = lock.stat().st_ino
    table = tmp_path / "locks"
    answers = []
    for kind, process, number in (
        ("FLOCK", 4711, inode),
        ("FLOCK", 4711, inode + 1),
        ("FLOCK", 4712, inode),
        ("-> FLOCK", 4711, inode),
    ):
        row = f"1: {kind} ADVISORY WRITE {process} 08:02:{number} 0 EOF"
        table.write_text(f"short row\n{row}\n", encoding="utf-8")
        answers.append(CrossProcessWatchLock.is_held(tmp_path, table))

    assert answers == [True, False, False, False]
    assert not CrossProcessWatchLock.is_held(tmp_path, tmp_path / "missing")
