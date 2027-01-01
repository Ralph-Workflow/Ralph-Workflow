from __future__ import annotations

import os
from typing import TYPE_CHECKING

from ralph.workspace.fs import FsWorkspace
from ralph.workspace.probe import DefaultWorkspaceChangeProbe, watch_a_checkout_move

if TYPE_CHECKING:
    from pathlib import Path

_PHASE = "development"
_NAME = "new.txt"
_ATTEMPTS = 200
_ONE_DAY = 86_400


class _WorkspaceWrittenToAsTheAttemptStarts(FsWorkspace):
    def __init__(self, root: Path, aside: Path) -> None:
        super().__init__(root)
        self._aside = aside
        self._started = False

    def peek_dirty_paths(self) -> list[str]:
        if not self._started:
            self._started = True
            (self._aside / _NAME).write_text("the agent's\n", encoding="utf-8")
        return []


def _changed_by(root: Path, aside: Path, *, age: int = 0) -> bool:
    workspace = _WorkspaceWrittenToAsTheAttemptStarts(root, aside)
    probe = DefaultWorkspaceChangeProbe()
    probe.observe_before(_PHASE, workspace)
    written = aside / _NAME
    if age:
        found = written.stat()
        os.utime(written, (found.st_atime - age, found.st_mtime - age))
    written.rename(root / _NAME)
    with watch_a_checkout_move(root, lambda: [_NAME]):
        pass
    return probe.has_changed(_PHASE, workspace)


def _folders(tmp_path: Path) -> tuple[Path, Path]:
    root, aside = tmp_path / "root", tmp_path / "aside"
    root.mkdir()
    aside.mkdir()
    return root, aside


def test_the_first_file_written_after_the_start_is_the_agents_change(tmp_path: Path) -> None:
    assert _changed_by(*_folders(tmp_path)) is True


def test_every_file_written_after_the_start_is_newer_than_the_start(tmp_path: Path) -> None:
    root, aside = _folders(tmp_path)
    workspace = _WorkspaceWrittenToAsTheAttemptStarts(root, aside)
    probe = DefaultWorkspaceChangeProbe()
    missed = []
    for number in range(_ATTEMPTS):
        phase = f"attempt {number}"
        probe.observe_before(phase, workspace)
        name = f"late{number}.txt"
        (root / name).write_text("the agent's\n", encoding="utf-8")
        with watch_a_checkout_move(root, lambda name=name: [name]):
            pass
        if not probe.has_changed(phase, workspace):
            missed.append(name)
        (root / name).unlink()
    assert missed == []


def test_an_older_file_that_comes_into_view_is_not_a_change(tmp_path: Path) -> None:
    assert _changed_by(*_folders(tmp_path), age=_ONE_DAY) is False
