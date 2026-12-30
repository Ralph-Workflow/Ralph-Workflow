from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Protocol

import pytest
from loguru import logger
from watchdog.events import (
    DirModifiedEvent,
    EventsLostEvent,
    FileModifiedEvent,
    FileMovedEvent,
)

from ralph.agents.invoke import (
    WorkspaceChangeClassifier,
    WorkspaceMonitor,
    WorkspaceWatchSeams,
)
from ralph.agents.invoke.lost_change_rescan import LostChangeRescan
from ralph.agents.invoke.missed_workspace_changes import path_changed_at
from ralph.agents.invoke.watchdog_event_queue import DroppingEventQueue
from ralph.workspace.awareness import release_workspace_awareness

if TYPE_CHECKING:
    import os
    from collections.abc import Callable, Iterator
    from pathlib import Path

_MORE_THAN_RALPH_HOLDS_AT_ONCE = 4200
_FLOOD = 20_000
_FOUND_WITHIN_SECONDS = 5.0


class _Handler(Protocol):
    def dispatch(self, event: object) -> None: ...


class _QuietObserver:
    def __init__(self, handlers: list[_Handler]) -> None:
        self._handlers = handlers
        self.event_queue = DroppingEventQueue(maxsize=4096)

    def schedule(self, event_handler: _Handler, path: str, **kwargs: object) -> None:
        del path, kwargs
        self._handlers.append(event_handler)

    def start(self) -> None:
        return

    def stop(self) -> None:
        return

    def join(self, timeout: float | None = None) -> None:
        del timeout


class _Watched:
    def __init__(
        self,
        root: Path,
        classifier: WorkspaceChangeClassifier | None,
        changed_at: Callable[[os.DirEntry[str]], float] = path_changed_at,
    ) -> None:
        handlers: list[_Handler] = []
        observer = _QuietObserver(handlers)
        self.queue = observer.event_queue
        self.active = threading.Event()
        self.monitor = WorkspaceMonitor(
            root,
            on_event=self.active.set,
            classifier=classifier,
            seams=WorkspaceWatchSeams(
                observer_factory=lambda: observer,
                supervise_in_background=False,
                rescan_delay_seconds=0.0,
                changed_at=changed_at,
            ),
        )
        self.monitor.start()
        self.dispatch = handlers[0].dispatch


@pytest.fixture
def watch(tmp_path: Path) -> Iterator[Callable[..., _Watched]]:
    started: list[_Watched] = []

    def _start(classifier: WorkspaceChangeClassifier | None = None) -> _Watched:
        started.append(_Watched(tmp_path, classifier))
        return started[-1]

    yield _start
    for watched in started:
        watched.monitor.stop()
    release_workspace_awareness(tmp_path)


@pytest.fixture
def shown() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(message.record["message"]), level="INFO")
    yield lines
    logger.remove(sink)


def _install_packages(watched: _Watched, root: Path) -> None:
    for index in range(_MORE_THAN_RALPH_HOLDS_AT_ONCE):
        watched.dispatch(FileModifiedEvent(str(root / "node_modules" / f"f{index}.js")))


def test_a_real_change_is_noticed_while_thousands_of_ignored_files_change(
    watch: Callable[..., _Watched], tmp_path: Path, shown: list[str]
) -> None:
    watched = watch()
    edited = str(tmp_path / "src" / "app.py")

    _install_packages(watched, tmp_path)
    watched.monitor.dispatch_event(FileModifiedEvent(edited))

    assert watched.monitor.event_count == 1
    assert watched.monitor.changed_files == {edited}
    assert watched.monitor.awareness_status["freshness"] == "current"
    assert shown == []


def test_a_file_moved_out_of_an_ignored_directory_is_still_handled(
    watch: Callable[..., _Watched], tmp_path: Path
) -> None:
    outside = str(tmp_path.parent / "node_modules" / "app.py")
    arrived = str(tmp_path / "src" / "app.py")
    watched = watch()

    watched.monitor.dispatch_event(FileMovedEvent(outside, arrived))

    assert watched.monitor.changed_files == {arrived}


def test_ignored_directories_count_when_the_settings_say_so(
    watch: Callable[..., _Watched], tmp_path: Path
) -> None:
    cached = str(tmp_path / "node_modules" / "a.js")
    watched = watch(WorkspaceChangeClassifier(weights={"cache": 1.0}))

    watched.monitor.dispatch_event(FileModifiedEvent(cached))

    assert watched.monitor.changed_files == {cached}


@pytest.mark.parametrize("position", [0, _FLOOD // 2, _FLOOD])
def test_an_edit_survives_a_flood_before_ralph_reads_the_queue(
    watch: Callable[..., _Watched], tmp_path: Path, shown: list[str], position: int
) -> None:
    watched = watch()
    edited = str(tmp_path / "src" / "app.py")
    packages = tmp_path / "node_modules"
    folder_changed = (DirModifiedEvent(str(packages)), "watch")

    for index in range(_FLOOD + 1):
        if index == position:
            watched.queue.put((FileModifiedEvent(edited), "watch"))
        watched.queue.put((FileModifiedEvent(f"{packages}/f{index}.js"), "watch"))
        watched.queue.put(folder_changed)

    [(event, _)] = [watched.queue.get_nowait() for _ in range(watched.queue.qsize())]
    watched.monitor.dispatch_event(event)
    assert watched.monitor.changed_files == {edited}
    assert shown == []


def test_an_edit_that_the_full_queue_dropped_is_found_on_disk(
    watch: Callable[..., _Watched], tmp_path: Path
) -> None:
    watched = watch()
    edited = tmp_path / "src" / "app.py"
    edited.parent.mkdir()
    edited.write_text("changed")
    for ignored in ("node_modules", ".agent/tmp", "__pycache__"):
        (tmp_path / ignored).mkdir(parents=True)
        (tmp_path / ignored / "built.py").write_text("written by a build tool")

    watched.queue.put((FileModifiedEvent(str(edited)), "watch"))
    for index in range(_MORE_THAN_RALPH_HOLDS_AT_ONCE):
        written = tmp_path / f"{index}.log"
        written.touch()
        watched.queue.put((FileModifiedEvent(str(written)), "watch"))

    assert watched.active.wait(_FOUND_WITHIN_SECONDS)
    assert watched.monitor.changed_files == {str(edited)}
    assert watched.monitor.event_count == 1


class _Rescans:
    def __init__(self, began: list[float], *, took: float = 0.0, complete: bool = True) -> None:
        wall = iter(began)
        ticks = iter([0.0, took, 0.0, took])
        self._expected = len(began) - 1
        self._complete = complete
        self.since: list[float] = []
        self.scanned = threading.Event()
        self.finished = threading.Event()
        self.rescan = LostChangeRescan(
            self._scan, lambda: next(wall), lambda: next(ticks), delay_seconds=0.0
        )

    def _scan(self, since: float) -> bool:
        self.since.append(since)
        if len(self.since) == self._expected:
            self.finished.set()
        else:
            self.rescan.request()
            self.rescan.request()
        self.scanned.set()
        return self._complete

    def run(self) -> list[float]:
        self.rescan.request()
        assert self.finished.wait(_FOUND_WITHIN_SECONDS)
        self.rescan.close()
        return self.since


def test_a_loss_during_a_rescan_leads_to_one_more_from_where_the_last_began() -> None:
    assert _Rescans([900.0, 1000.0, 1010.0]).run() == [940.0, 1000.0]


def test_a_rescan_that_did_not_finish_is_repeated_from_the_same_time() -> None:
    assert _Rescans([900.0, 1000.0, 1010.0], complete=False).run() == [940.0, 940.0]


def test_a_rescan_leaves_out_changes_from_before_the_watch_began() -> None:
    assert _Rescans([997.0, 1000.0]).run() == [997.0]


def test_after_a_long_scan_further_losses_wait_before_the_next_one() -> None:
    rescans = _Rescans([900.0, 1000.0, 1000.0], took=10.0)

    rescans.rescan.request()
    assert rescans.scanned.wait(_FOUND_WITHIN_SECONDS)

    assert not rescans.finished.wait(0.1)
    rescans.rescan.close()


def test_a_rescan_that_outlives_its_watch_tells_the_next_watch_nothing(
    tmp_path: Path,
) -> None:
    began = threading.Event()
    go_on = threading.Event()

    def _slow_changed_at(entry: os.DirEntry[str]) -> float:
        began.set()
        go_on.wait(_FOUND_WITHIN_SECONDS)
        return entry.stat().st_ctime

    first = _Watched(tmp_path, None, changed_at=_slow_changed_at)
    (tmp_path / "app.py").write_text("changed")
    first.monitor.dispatch_event(EventsLostEvent(str(tmp_path), is_directory=True))
    assert began.wait(_FOUND_WITHIN_SECONDS)
    scans = [thread for thread in threading.enumerate() if isinstance(thread, threading.Timer)]
    first.monitor.stop()
    second = _Watched(tmp_path, None)

    go_on.set()
    for scan in scans:
        scan.join(_FOUND_WITHIN_SECONDS)

    assert second.monitor.event_count == 0
    second.monitor.stop()
    release_workspace_awareness(tmp_path)


def test_losses_reported_by_the_system_are_explained_once(
    watch: Callable[..., _Watched], tmp_path: Path, shown: list[str]
) -> None:
    lost = EventsLostEvent(str(tmp_path), is_directory=True)
    first = watch()
    for _ in range(3):
        first.monitor.dispatch_event(lost)
    first.monitor.stop()
    watch().monitor.dispatch_event(lost)

    [line] = shown
    assert str(tmp_path) in line
    assert "You do not need to do anything" in line
