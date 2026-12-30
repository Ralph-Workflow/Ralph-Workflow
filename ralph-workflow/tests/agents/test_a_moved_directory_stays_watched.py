from __future__ import annotations

import os
import sys
import warnings
from typing import TYPE_CHECKING

import pytest

if sys.platform != "linux":
    pytest.skip("inotify exists only on Linux", allow_module_level=True)

from loguru import logger
from watchdog.observers.inotify import InotifyObserver, InotifyWatchGroup
from watchdog.observers.inotify_c import WATCHDOG_ALL_EVENTS, InotifyFD

from ralph.agents.invoke.move_safe_observer import (
    MoveSafeWatchGroup,
    Observer,
    observer_class_for,
)
from ralph.agents.invoke.watchdog_observer import create_watchdog_observer

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


class _Watched:
    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self.reader = InotifyFD()
        self.group = MoveSafeWatchGroup(
            self.reader, os.fsencode(workspace), event_mask=WATCHDOG_ALL_EVENTS, is_recursive=True
        )

    def deliver_events(self) -> set[str]:
        names: set[str] = set()
        for event in self.reader.read_events():
            names.add(os.fsdecode(event.name))
            self.group.on_event(event)
        return names

    def give_up_waiting_for_the_second_half_of_a_move(self, directory: Path) -> None:
        self.group.remove_watched_directory(os.fsencode(directory))

    def sees_an_edit_in(self, directory: Path) -> bool:
        (directory / "edit.py").touch()
        (self.workspace / "marker.py").touch()
        return "edit.py" in self.deliver_events()


@pytest.fixture
def watched(tmp_path: Path) -> Iterator[_Watched]:
    (tmp_path / "work" / "pkg" / "sub").mkdir(parents=True)
    made = _Watched(tmp_path / "work")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        yield made
    made.reader.close()


def test_a_directory_moved_out_and_back_under_a_new_name_stays_watched(watched: _Watched) -> None:
    old, new = watched.workspace / "pkg", watched.workspace / "renamed"
    outside = watched.workspace.parent / "elsewhere"

    old.rename(outside)
    outside.rename(new)
    watched.deliver_events()
    watched.give_up_waiting_for_the_second_half_of_a_move(old)

    assert watched.sees_an_edit_in(new)
    assert watched.sees_an_edit_in(new / "sub")


def test_a_directory_created_and_moved_at_once_stays_watched(watched: _Watched) -> None:
    unpacked = watched.workspace / "Temp" / "unpacked"
    installed = watched.workspace / "installed"
    (unpacked / "locales").mkdir(parents=True)
    unpacked.rename(installed)
    watched.deliver_events()

    assert watched.sees_an_edit_in(installed)
    assert watched.sees_an_edit_in(installed / "locales")


def test_a_directory_that_leaves_the_workspace_is_no_longer_watched(watched: _Watched) -> None:
    outside = watched.workspace.parent / "elsewhere"

    (watched.workspace / "pkg").rename(outside)
    watched.deliver_events()
    watched.give_up_waiting_for_the_second_half_of_a_move(watched.workspace / "pkg")

    assert not watched.sees_an_edit_in(outside)


class _RenamedMethod(InotifyWatchGroup):
    _add_callback = None


class _ChangedSignature(InotifyWatchGroup):
    def _insert_node(self, path: bytes, wd: int, parent: object) -> None:
        del path, wd, parent


@pytest.mark.parametrize(
    ("library", "changed"),
    [(_RenamedMethod, "_add_callback"), (_ChangedSignature, "_insert_node")],
)
def test_a_library_with_other_internals_is_used_unchanged_and_named_once_in_the_log(
    library: type[InotifyWatchGroup], changed: str
) -> None:
    lines: list[str] = []
    sink = logger.add(lambda line: lines.append(str(line)), level="WARNING", format="{message}")
    try:
        chosen = [observer_class_for(library), observer_class_for(library)]
    finally:
        logger.remove(sink)

    assert chosen == [InotifyObserver, InotifyObserver]
    assert len(lines) == 1
    assert changed in lines[0]


def test_the_installed_library_gets_the_observer_that_follows_moves() -> None:
    assert isinstance(create_watchdog_observer(), Observer)
