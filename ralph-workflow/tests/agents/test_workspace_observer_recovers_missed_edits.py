from __future__ import annotations

import os
from contextlib import suppress
from typing import TYPE_CHECKING

import pytest
from watchdog.events import FileModifiedEvent

from ralph.agents.invoke import WorkspaceMonitor, WorkspaceWatchSeams
from ralph.agents.invoke.missed_workspace_changes import (
    MAX_MISSED_CHANGES,
    RESCAN_BUDGET_SECONDS,
    UNDELIVERED_EVENT_SECONDS,
    find_missed_changes,
)
from ralph.workspace.awareness import awareness_for_workspace, release_workspace_awareness

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

_LONG_BEFORE = 100.0
_LAST_HEALTHY = 1000.0
_WHILE_DOWN = 1003.0


class _FakeObserver:
    def __init__(self, world: _World) -> None:
        self._world = world
        self.alive = False
        self.handler: object = None
        world.observers.append(self)

    def schedule(self, event_handler: object, path: str, **kwargs: object) -> None:
        del path, kwargs
        self.handler = event_handler

    def start(self) -> None:
        self.alive = True

    def stop(self) -> None:
        self.alive = False

    def join(self, timeout: float | None = None) -> None:
        del timeout
        self._world.while_joining()

    def is_alive(self) -> bool:
        return self.alive


class _World:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.observers: list[_FakeObserver] = []
        self.now = _LAST_HEALTHY
        self.changed: dict[str, float] = {}
        self.scan_now = 0.0
        self.scan_step = 0.0
        self.while_restarting: Callable[[], object] = lambda: None
        self.while_joining: Callable[[], object] = lambda: None

    def monitor(self) -> WorkspaceMonitor:
        return WorkspaceMonitor(
            self.root,
            seams=WorkspaceWatchSeams(
                observer_factory=lambda: _FakeObserver(self),
                observer_restart_sleep=lambda _seconds: self.while_restarting(),
                supervise_in_background=False,
                wall_clock=lambda: self.now,
                changed_at=self.changed_at,
                scan_clock=self.scan_clock,
            ),
        )

    def scan_clock(self) -> float:
        self.scan_now += self.scan_step
        return self.scan_now

    def changed_at(self, entry: os.DirEntry[str]) -> float:
        return self.changed.get(os.path.relpath(entry.path, self.root), _LONG_BEFORE)

    def write(self, relative: str, at: float) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        self.changed[relative] = at
        return path

    def crash_and_supervise(self) -> None:
        self.observers[-1].alive = False
        self.now = _WHILE_DOWN
        WorkspaceMonitor.supervise_observers_once()

    def freshness(self) -> object:
        return awareness_for_workspace(self.root).snapshot()["freshness"]


@pytest.fixture
def world(tmp_path: Path) -> Iterator[_World]:
    (tmp_path / "work").mkdir()
    made = _World(tmp_path / "work")
    yield made
    release_workspace_awareness(made.root)


def test_edits_made_while_nothing_read_events_are_reported_after_the_restart(
    world: _World,
) -> None:
    world.write("untouched.py", _LONG_BEFORE)
    monitor = world.monitor()
    monitor.start()
    edited = world.write("pkg/edited.py", _WHILE_DOWN)
    world.write("node_modules/dep/index.js", _WHILE_DOWN)
    world.write(".git/config.py", _WHILE_DOWN)
    world.write("tmp/scratch.py", _WHILE_DOWN)
    world.write("pkg/run.log", _WHILE_DOWN)
    try:
        world.crash_and_supervise()

        assert monitor.changed_files == {str(edited)}
        assert monitor.event_count == 1
    finally:
        monitor.stop()


def test_a_restart_without_missed_edits_is_not_activity(world: _World) -> None:
    world.write("untouched.py", _LONG_BEFORE)
    monitor = world.monitor()
    monitor.start()
    try:
        world.crash_and_supervise()

        assert len(world.observers) == 2
        assert monitor.event_count == 0
        assert monitor.last_event_at is None
    finally:
        monitor.stop()


def test_an_edit_seen_before_the_last_healthy_check_is_not_reported_again(world: _World) -> None:
    monitor = world.monitor()
    monitor.start()
    world.write("seen.py", _LAST_HEALTHY + 10)
    world.now = _LAST_HEALTHY + 60
    WorkspaceMonitor.supervise_observers_once()
    try:
        world.observers[-1].alive = False
        WorkspaceMonitor.supervise_observers_once()

        assert monitor.event_count == 0
    finally:
        monitor.stop()


def test_the_index_is_stale_after_a_restart_until_the_next_refresh(world: _World) -> None:
    monitor = world.monitor()
    monitor.start()
    late = world.monitor()
    try:
        world.crash_and_supervise()
        assert world.freshness() == "stale"

        late.start()
        assert world.freshness() == "stale"

        awareness_for_workspace(world.root).set_freshness("current")
        assert world.freshness() == "current"
    finally:
        late.stop()
        monitor.stop()


def test_a_monitor_that_joins_during_the_restart_receives_events(world: _World) -> None:
    first, late = world.monitor(), world.monitor()
    joined_as: list[object] = []

    def join() -> None:
        late.start()
        joined_as.append(late.awareness_status["freshness"])

    world.while_restarting = join
    first.start()
    try:
        world.crash_and_supervise()
        assert joined_as == ["live_fallback"]
        assert late.awareness_status["freshness"] == "current"

        source = world.write("app.py", _LONG_BEFORE)
        late.dispatch_event(FileModifiedEvent(str(source)))
        assert late.event_count == 1
        assert first.event_count == 1
    finally:
        late.stop()
        first.stop()


def test_a_monitor_stopped_during_the_restart_leaves_no_watch_behind(world: _World) -> None:
    monitor = world.monitor()

    def stop_once() -> None:
        world.while_joining = lambda: None
        monitor.stop()

    monitor.start()
    world.while_joining = stop_once
    try:
        world.crash_and_supervise()

        assert not any(observer.alive for observer in world.observers)
        assert str(world.root) not in dict(WorkspaceMonitor.shared_watch_snapshot())
    finally:
        with suppress(RuntimeError):
            monitor.stop()

    again = world.monitor()
    again.start()
    try:
        assert again.awareness_status["freshness"] == "current"
    finally:
        again.stop()


def test_the_watch_survives_when_its_first_monitor_has_already_stopped(world: _World) -> None:
    first, second = world.monitor(), world.monitor()
    first.start()
    second.start()
    first.stop()
    try:
        world.crash_and_supervise()

        assert world.observers[-1].alive
        assert second.awareness_status["freshness"] == "current"
    finally:
        second.stop()


def test_a_scan_that_stops_early_is_not_reported_as_current(world: _World) -> None:
    monitor = world.monitor()
    monitor.start()
    world.scan_step = RESCAN_BUDGET_SECONDS
    late = world.monitor()
    try:
        world.crash_and_supervise()
        late.start()

        for seen in (monitor, late):
            assert seen.awareness_status["freshness"] == "stale"
            assert seen.awareness_status["cause"] == "missed_changes_scan_incomplete"
        assert world.freshness() == "stale"

        awareness_for_workspace(world.root).set_freshness("stale", cause="refresh_timed_out")
        assert monitor.awareness_status["freshness"] == "stale"

        awareness_for_workspace(world.root).set_freshness("current")
        assert monitor.awareness_status["freshness"] == "current"
        assert world.freshness() == "current"
    finally:
        late.stop()
        monitor.stop()


def test_the_scan_gives_up_at_its_time_limit(world: _World) -> None:
    world.write("app.py", _WHILE_DOWN)
    ticks = iter([0.0, RESCAN_BUDGET_SECONDS])

    missed = find_missed_changes(
        world.root,
        _LAST_HEALTHY,
        ignores_tree=lambda _path: False,
        changed_at=world.changed_at,
        now=lambda: next(ticks),
    )

    assert missed.paths == ()
    assert not missed.complete


def test_the_scan_includes_events_that_the_reader_may_still_have_held(world: _World) -> None:
    held = world.write("held.py", _LAST_HEALTHY - UNDELIVERED_EVENT_SECONDS / 2)
    world.write("old.py", _LAST_HEALTHY - UNDELIVERED_EVENT_SECONDS * 2)

    missed = find_missed_changes(
        world.root,
        _LAST_HEALTHY,
        ignores_tree=lambda _path: False,
        changed_at=world.changed_at,
    )

    assert missed.paths == (str(held),)
    assert missed.complete
    assert len(missed.paths) < MAX_MISSED_CHANGES
