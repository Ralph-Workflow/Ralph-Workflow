from __future__ import annotations

import importlib.util
import os
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if sys.platform != "linux":
    pytest.skip("inotify exists only on Linux", allow_module_level=True)

from watchdog.observers.inotify_c import WATCHDOG_ALL_EVENTS, InotifyFD

from ralph.agents.invoke import WorkspaceMonitor, WorkspaceWatchSeams
from ralph.agents.invoke.move_safe_observer import MoveSafeWatchGroup
from ralph.agents.invoke.watchdog_observer import create_watchdog_observer
from ralph.agents.watch_capacity import (
    inotify_watch_user_total,
    process_inotify_watch_count,
    refusal_to_watch,
)
from ralph.workspace.awareness import release_workspace_awareness

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_folders_whose_events_are_dropped_do_not_count": (
        "the call was renamed because it now returns why a project is not watched instead of "
        "True, and None instead of False; what is refused and what is watched stays the same"
    ),
    "test_too_many_folders_that_matter_are_still_refused": (
        "the call was renamed because it now returns why a project is not watched instead of "
        "True, and None instead of False; what is refused and what is watched stays the same"
    ),
}

_BUDGET = 12
_DROPPED = ("tmp", "node_modules", ".git", ".venv", ".agent/tmp")


def _rule(workspace: Path) -> Callable[[str], bool]:
    def leaves_out(path: str) -> bool:
        place = f"/{Path(path).relative_to(workspace).as_posix()}/"
        return any(f"/{dropped}/" in place for dropped in _DROPPED)

    return leaves_out


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "work"
    (root / "src" / "pkg").mkdir(parents=True)
    for dropped in _DROPPED:
        for number in range(_BUDGET):
            (root / dropped / f"d{number}" / "deep").mkdir(parents=True)
    return root


class _Watched:
    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self.reader = InotifyFD()
        self.group = MoveSafeWatchGroup(
            self.reader,
            os.fsencode(workspace),
            event_mask=WATCHDOG_ALL_EVENTS,
            is_recursive=True,
            leaves_out=_rule(workspace),
        )

    def deliver_events(self) -> set[str]:
        names: set[str] = set()
        for event in self.reader.read_events():
            names.add(os.fsdecode(event.name))
            self.group.on_event(event)
        return names

    def sees_an_edit_in(self, directory: Path) -> bool:
        (directory / "edit.py").touch()
        (self.workspace / "marker.py").touch()
        return "edit.py" in self.deliver_events()


@pytest.fixture
def watched(workspace: Path) -> Iterator[_Watched]:
    made = _Watched(workspace)
    yield made
    made.reader.close()


def test_folders_whose_events_are_dropped_do_not_count(workspace: Path) -> None:
    assert refusal_to_watch(workspace, _BUDGET, None, 0)
    assert not refusal_to_watch(workspace, _BUDGET, None, 0, leaves_out=_rule(workspace))


def test_too_many_folders_that_matter_are_still_refused(workspace: Path) -> None:
    for number in range(_BUDGET):
        (workspace / "src" / f"m{number}").mkdir()

    assert refusal_to_watch(workspace, _BUDGET, None, 0, leaves_out=_rule(workspace))


def test_only_folders_that_matter_get_a_watch(workspace: Path) -> None:
    before = process_inotify_watch_count()
    watched = _Watched(workspace)
    after = process_inotify_watch_count()

    try:
        assert before is not None
        assert after is not None
        assert after - before == len(("work", "src", "pkg", ".agent"))
        assert watched.sees_an_edit_in(workspace / "src" / "pkg")
        assert not any(watched.sees_an_edit_in(workspace / name / "d1") for name in _DROPPED)
    finally:
        watched.reader.close()


def test_a_link_to_a_folder_elsewhere_gets_no_watch(workspace: Path, tmp_path: Path) -> None:
    (tmp_path / "elsewhere").mkdir()
    (workspace / "src" / "link").symlink_to(tmp_path / "elsewhere")
    before = process_inotify_watch_count()
    watched = _Watched(workspace)
    after = process_inotify_watch_count()
    watched.reader.close()

    assert before is not None
    assert after is not None
    assert after - before == len(("work", "src", "pkg", ".agent"))


def test_folders_made_later_follow_the_same_rule(watched: _Watched) -> None:
    (watched.workspace / "src" / "new").mkdir()
    (watched.workspace / "src" / "node_modules").mkdir()
    watched.deliver_events()
    (watched.workspace / "src" / "new" / "deeper").mkdir()
    watched.deliver_events()

    assert watched.sees_an_edit_in(watched.workspace / "src" / "new" / "deeper")
    assert not watched.sees_an_edit_in(watched.workspace / "src" / "node_modules")


@pytest.mark.parametrize("source", ["tmp/d1", "node_modules"])
def test_a_folder_moved_out_of_a_dropped_place_is_watched(watched: _Watched, source: str) -> None:
    target = watched.workspace / "src" / "taken"
    (watched.workspace / source / "inner").mkdir()
    (watched.workspace / source).rename(target)
    watched.deliver_events()

    assert watched.sees_an_edit_in(target)
    assert watched.sees_an_edit_in(target / "inner")


def test_a_folder_moved_into_a_dropped_place_gets_no_new_watches(watched: _Watched) -> None:
    target = watched.workspace / "tmp" / "pkg"
    (watched.workspace / "src" / "pkg").rename(target)
    watched.deliver_events()
    watched.group.remove_watched_directory(os.fsencode(watched.workspace / "src" / "pkg"))
    (target / "later").mkdir()
    watched.deliver_events()

    assert not watched.sees_an_edit_in(target)
    assert not watched.sees_an_edit_in(target / "later")


def test_a_whole_tree_moved_in_is_watched_without_its_dropped_folders(
    watched: _Watched, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    (outside / "lib" / "deep").mkdir(parents=True)
    (outside / "node_modules" / "left").mkdir(parents=True)
    target = watched.workspace / "src" / "lib"
    outside.rename(target)
    watched.deliver_events()

    assert watched.sees_an_edit_in(target / "lib" / "deep")
    assert not watched.sees_an_edit_in(target / "node_modules" / "left")


class _Lock:
    def try_acquire(self, workspace_root: Path) -> str | None:
        del workspace_root
        return None

    def claimed_owner_id(self, workspace_root: Path) -> str | None:
        del workspace_root
        return "us:1"

    def last_released_holder(self, workspace_root: Path) -> str | None:
        del workspace_root
        return None

    def release(self, workspace_root: Path, owner_id: str) -> None:
        del workspace_root, owner_id


def test_a_workspace_full_of_dropped_folders_is_watched_and_edits_arrive(workspace: Path) -> None:
    changed = threading.Event()
    monitor = WorkspaceMonitor(
        workspace,
        on_event=changed.set,
        host_budget=_BUDGET,
        live_watch_total=0,
        seams=WorkspaceWatchSeams(
            watch_lock=_Lock(),
            observer_factory=create_watchdog_observer,
            supervise_in_background=False,
        ),
    )
    draft = workspace / "tmp" / "draft.py"
    draft.write_text("x = 1\n", encoding="utf-8")
    before = process_inotify_watch_count()
    try:
        monitor.start()
        after = process_inotify_watch_count()
        assert monitor.awareness_status["cause"] is None
        assert before is not None
        assert after is not None
        assert after - before == len(("work", "src", "pkg", ".agent"))

        draft.rename(workspace / "src" / "final.py")

        assert changed.wait(timeout=5.0)
    finally:
        monitor.stop()
        release_workspace_awareness(workspace)


def test_every_folder_counts_when_the_observer_cannot_leave_folders_out(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("platform.system", lambda: "Darwin")
    spec = importlib.util.find_spec("ralph.agents.invoke.watchdog_observer")
    assert spec is not None
    assert spec.loader is not None
    elsewhere = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(elsewhere)
    monkeypatch.setattr(
        "ralph.agents.invoke._workspace.can_leave_folders_out", elsewhere.can_leave_folders_out
    )
    monitor = WorkspaceMonitor(
        workspace,
        host_budget=_BUDGET,
        live_watch_total=0,
        seams=WorkspaceWatchSeams(watch_lock=_Lock(), supervise_in_background=False),
    )

    try:
        monitor.start()
        assert monitor.awareness_status["cause"] == "watch_capacity_predicted"
    finally:
        monitor.stop()
        release_workspace_awareness(workspace)


def _process(proc: Path, number: int, watches: int) -> None:
    (proc / str(number) / "fd").mkdir(parents=True)
    (proc / str(number) / "fdinfo").mkdir()
    (proc / str(number) / "fd" / "5").symlink_to("anon_inode:inotify")
    lines = [f"inotify wd:{wd:x} ino:1 sdev:1 mask:2\n" for wd in range(watches)]
    (proc / str(number) / "fdinfo" / "5").write_text("pos:\t0\n" + "".join(lines), encoding="utf-8")


def test_the_watches_of_all_processes_are_added_up(tmp_path: Path) -> None:
    _process(tmp_path, 11, 3)
    _process(tmp_path, 12, 4)
    (tmp_path / "self").mkdir()

    assert inotify_watch_user_total(tmp_path) == 7


def test_a_process_that_ends_during_the_count_is_skipped(tmp_path: Path) -> None:
    _process(tmp_path, 11, 3)
    (tmp_path / "12").mkdir()
    (tmp_path / "13").symlink_to(tmp_path / "gone")

    assert inotify_watch_user_total(tmp_path) == 3
