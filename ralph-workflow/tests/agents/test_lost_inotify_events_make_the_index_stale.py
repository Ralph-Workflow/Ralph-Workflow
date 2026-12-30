from __future__ import annotations

import logging
import os
import sys
from typing import TYPE_CHECKING

import pytest

if sys.platform != "linux":
    pytest.skip("inotify exists only on Linux", allow_module_level=True)

from loguru import logger
from watchdog.events import EventsLostEvent, FileModifiedEvent
from watchdog.observers.inotify_c import (
    WATCHDOG_ALL_EVENTS,
    InotifyConstants,
    InotifyEvent,
    InotifyFD,
    WatchDescriptor,
)

from ralph.agents.invoke import WorkspaceMonitor, WorkspaceWatchSeams
from ralph.agents.invoke.move_safe_observer import MoveSafeWatchGroup
from ralph.agents.invoke.watchdog_observer import create_watchdog_observer
from ralph.workspace.awareness import awareness_for_workspace, release_workspace_awareness

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


class _QuietObserver:
    def schedule(self, event_handler: object, path: str, **kwargs: object) -> None:
        del event_handler, path, kwargs

    def start(self) -> None:
        return

    def stop(self) -> None:
        return

    def join(self, timeout: float | None = None) -> None:
        del timeout


RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_repeated_losses_are_logged_once_until_the_next_refresh": (
        "the line is for debugging only: nothing is left for the user to do, because real changes "
        "are no longer pushed out by ignored files and Ralph keeps watching new directories"
    ),
}


@pytest.fixture
def losses_logged() -> Iterator[list[tuple[str, str]]]:
    lines: list[tuple[str, str]] = []
    sink = logger.add(
        lambda message: lines.append((message.record["level"].name, message.record["message"])),
        level="DEBUG",
        filter=lambda record: "file changes at once" in record["message"],
    )
    yield lines
    logger.remove(sink)


@pytest.fixture
def monitor(tmp_path: Path) -> Iterator[WorkspaceMonitor]:
    made = WorkspaceMonitor(
        tmp_path,
        seams=WorkspaceWatchSeams(observer_factory=_QuietObserver, supervise_in_background=False),
    )
    made.start()
    yield made
    made.stop()
    release_workspace_awareness(tmp_path)


def _freshness(root: Path) -> object:
    return awareness_for_workspace(root).snapshot()["freshness"]


def test_lost_events_make_the_index_stale_until_the_next_refresh(
    monitor: WorkspaceMonitor, tmp_path: Path
) -> None:
    monitor.dispatch_event(EventsLostEvent(str(tmp_path), is_directory=True))

    assert _freshness(tmp_path) == "stale"
    assert monitor.awareness_status["freshness"] == "stale"
    assert monitor.awareness_status["cause"] == "workspace_events_lost"

    monitor.dispatch_event(FileModifiedEvent(str(tmp_path / "seen.py")))
    assert _freshness(tmp_path) == "stale"

    awareness_for_workspace(tmp_path).set_freshness("current")
    assert monitor.awareness_status["freshness"] == "current"


def test_lost_events_are_not_counted_as_agent_activity(
    monitor: WorkspaceMonitor, tmp_path: Path
) -> None:
    monitor.dispatch_event(EventsLostEvent(str(tmp_path), is_directory=True))

    assert monitor.event_count == 0
    assert monitor.changed_files == set()


def test_repeated_losses_are_logged_once_until_the_next_refresh(
    monitor: WorkspaceMonitor, tmp_path: Path, losses_logged: list[tuple[str, str]]
) -> None:
    lost = EventsLostEvent(str(tmp_path), is_directory=True)
    for _ in range(3):
        monitor.dispatch_event(lost)

    [(level, line)] = losses_logged
    assert level == "DEBUG"
    assert str(tmp_path) in line

    awareness_for_workspace(tmp_path).set_freshness("current")
    monitor.dispatch_event(lost)
    assert len(losses_logged) == 2


def test_the_library_prints_no_lines_of_its_own_about_an_overflow(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    create_watchdog_observer()
    reader = InotifyFD()
    group = MoveSafeWatchGroup(
        reader, os.fsencode(tmp_path), event_mask=WATCHDOG_ALL_EVENTS, is_recursive=True
    )
    try:
        with caplog.at_level(logging.WARNING):
            reader.handle_event(
                InotifyEvent(WatchDescriptor(-1), InotifyConstants.IN_Q_OVERFLOW, 0, b"")
            )
            logging.getLogger("watchdog.observers.inotify").warning("another library warning")
        assert group.is_active
    finally:
        reader.close()

    assert caplog.messages == ["another library warning"]
