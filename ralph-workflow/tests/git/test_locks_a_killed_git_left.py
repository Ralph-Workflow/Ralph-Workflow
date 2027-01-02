from __future__ import annotations

import os
import time
from typing import TYPE_CHECKING

import pytest

from ralph.git.live_git_process import free_left_locks, name_left_locks

if TYPE_CHECKING:
    from pathlib import Path

_NAMES = (
    "index.lock",
    "HEAD.lock",
    "CHERRY_PICK_HEAD.lock",
    "AUTO_MERGE.lock",
    "REBASE_HEAD.lock",
    "rebase-merge/git-rebase-todo.lock",
    "rebase-merge/author-script.lock",
    "rebase-merge/message.lock",
    "rebase-merge/stopped-sha.lock",
)
_OTHERS = ("config.lock", "packed-refs.lock", "ORIG_HEAD.lock", "rebase-merge/done.lock")
_HOUR = 3600
_RUNNING_FOR = 60


class _Worktree:
    def __init__(self, folder: Path) -> None:
        self.root = folder / "run"
        self.git_dir = folder / "gitdir"
        self.proc = folder / "proc"
        self.looks: list[float] = []
        (self.git_dir / "rebase-merge").mkdir(parents=True)
        self.root.mkdir()
        self.proc.mkdir()
        (self.proc / "uptime").write_text(f"{2 * _HOUR}.00 0.00\n", encoding="utf-8")
        ticks = (2 * _HOUR - _RUNNING_FOR) * os.sysconf("SC_CLK_TCK")
        self.process(os.getpid(), "python", ticks)

    def process(self, pid: int, name: str, ticks: int = 1) -> Path:
        folder = self.proc / str(pid)
        folder.mkdir()
        fields = " ".join(["S", *["0"] * 18, str(ticks), *["0"] * 30])
        (folder / "stat").write_text(f"{pid} ({name}) {fields}\n", encoding="utf-8")
        (folder / "comm").write_text(f"{name}\n", encoding="utf-8")
        (folder / "status").write_text("State:\tS (sleeping)\n", encoding="utf-8")
        return folder

    def left(self, name: str, *, age: float = _HOUR) -> Path:
        lock = self.git_dir / name
        lock.write_text("half", encoding="utf-8")
        past = time.time() - age
        os.utime(lock, (past, past))
        return lock

    def free(self) -> None:
        free_left_locks(self.root, self.git_dir, sleep=self.looks.append, proc_root=self.proc)


@pytest.fixture
def worktree(tmp_path: Path) -> _Worktree:
    return _Worktree(tmp_path)


@pytest.mark.parametrize("name", _NAMES)
def test_an_old_lock_nobody_holds_is_removed(worktree: _Worktree, name: str) -> None:
    lock = worktree.left(name)

    worktree.free()

    assert not lock.exists()
    assert worktree.looks == [2.0]


@pytest.mark.parametrize("name", _NAMES)
@pytest.mark.parametrize("readable", [True, False])
def test_a_lock_stays_while_git_is_at_work(worktree: _Worktree, name: str, readable: bool) -> None:
    lock = worktree.left(name)
    program = worktree.process(4711, "git")
    if readable:
        (program / "cwd").symlink_to(worktree.root)
    else:
        (program / "cwd").write_text("not a link, so it cannot be read", encoding="utf-8")

    worktree.free()

    assert lock.exists()


@pytest.mark.parametrize("name", _NAMES)
def test_a_lock_from_after_the_start_stays(worktree: _Worktree, name: str) -> None:
    lock = worktree.left(name, age=10)

    worktree.free()

    assert lock.exists()


@pytest.mark.parametrize("name", _NAMES)
def test_a_lock_that_changes_meanwhile_stays(worktree: _Worktree, name: str) -> None:
    lock = worktree.left(name)

    free_left_locks(
        worktree.root,
        worktree.git_dir,
        sleep=lambda _seconds: lock.write_text("of somebody else", encoding="utf-8") and None,
        proc_root=worktree.proc,
    )

    assert lock.read_text(encoding="utf-8") == "of somebody else"


@pytest.mark.parametrize("name", _NAMES)
def test_a_lock_that_is_a_link_stays_and_so_does_what_it_points_to(
    worktree: _Worktree, name: str
) -> None:
    target = worktree.left("somebody's file")
    lock = worktree.git_dir / name
    lock.symlink_to(target)

    worktree.free()

    assert lock.is_symlink()
    assert target.read_text(encoding="utf-8") == "half"


def test_other_locks_stay_and_are_named(worktree: _Worktree) -> None:
    locks = [worktree.left(name) for name in _OTHERS]

    worktree.free()

    assert all(lock.exists() for lock in locks)
    assert all(str(lock) in name_left_locks(worktree.git_dir) for lock in locks)


@pytest.mark.parametrize(("before_the_start", "stays"), [(0.3, False), (0.0, True)])
def test_a_start_right_after_the_kill_still_removes_the_lock(
    worktree: _Worktree, before_the_start: float, stays: bool
) -> None:
    lock = worktree.left("index.lock", age=_RUNNING_FOR + before_the_start)

    worktree.free()

    assert lock.exists() is stays
