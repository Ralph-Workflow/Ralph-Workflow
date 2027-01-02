from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from loguru import logger

from ralph.git.merge import WORKTREE_FOUND, worktree_lookup
from tests.test_an_open_git_operation_is_left_alone import _DefaultProject

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_branch_name_in_another_encoding_stops_no_landing": (
        "On macOS supply the non-UTF-8 branch in the rebase record because APFS rejects its ref filename."
    ),
}

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(60)]


@pytest.fixture
def project(tmp_path: Path) -> _DefaultProject:
    base = tmp_path / uuid4().hex
    base.mkdir()
    project = _DefaultProject(base)
    project.commit(project.main, "more.txt", "more\n")
    project.commit(project.main, "side.txt", "main\n")
    project.git(project.main, "push", "-q")
    project.git(project.run, "merge", "-q", "--ff-only", "main")
    project.side_commits()
    return project


@pytest.fixture
def warnings() -> Iterator[list[str]]:
    said: list[str] = []
    sink = logger.add(lambda message: said.append(str(message)), level="WARNING")
    yield said
    logger.remove(sink)


_LOCKED: dict[str, Callable[[Path], Path]] = {
    "link to git": lambda checkout: checkout / ".git",
    "folder": lambda checkout: checkout,
}


@pytest.fixture
def lock() -> Iterator[Callable[[Path], None]]:
    locked: list[tuple[Path, int]] = []

    def _lock(path: Path) -> None:
        locked.append((path, path.stat().st_mode))
        path.chmod(0)

    yield _lock
    for path, mode in reversed(locked):
        path.chmod(mode)


@pytest.mark.parametrize("locked", list(_LOCKED))
def test_an_unrelated_checkout_that_cannot_be_opened_stops_no_landing(
    project: _DefaultProject, lock: Callable[[Path], None], locked: str
) -> None:
    other = project.base / "other"
    project.git(project.main, "checkout", "-q", "side")
    project.git(project.main, "worktree", "add", "-q", "--detach", str(other), "main")
    lock(_LOCKED[locked](other))
    tip = project.commit(project.run, "work.txt", "landed\n")

    assert project.land(remote=False).fast_forwarded

    assert project.git(project.main, "rev-parse", "main") == tip


def _rebasing_checkout(project: _DefaultProject, branch: str | bytes, *options: str) -> Path:
    checkout = project.base / "rebasing"
    project.git(project.main, "checkout", "-q", "side")
    added = ["git", "worktree", "add", "-q", "--detach", str(checkout), "main"]
    subprocess.run(added, cwd=project.main, check=True, timeout=20)
    switch = ["git", "checkout", "-q", *(["-B"] if branch != "main" else []), branch]
    subprocess.run(switch, cwd=checkout, check=True, timeout=20)
    project.git(checkout, "rebase", "-q", *options, "side", check=False)
    assert project.git(checkout, "branch", "--show-current") == ""
    return checkout


def test_a_branch_name_in_another_encoding_stops_no_landing(project: _DefaultProject) -> None:
    branch = b"caf\xe9"
    if sys.platform == "darwin":
        checkout = _rebasing_checkout(project, "cafe")
        git_dir = project.git(checkout, "rev-parse", "--absolute-git-dir")
        (Path(git_dir) / "rebase-merge/head-name").write_bytes(b"refs/heads/" + branch + b"\n")
    else:
        _rebasing_checkout(project, branch)
    tip = project.commit(project.run, "work.txt", "landed\n")

    assert project.land(remote=False).fast_forwarded

    assert project.git(project.main, "rev-parse", "main") == tip


_OUT_OF_REACH: dict[str, Callable[[Path, Callable[[Path], None]], object]] = {
    "deleted": lambda checkout, _lock: shutil.rmtree(checkout),
    "locked": lambda checkout, lock: lock(checkout),
    "without a link to git": lambda checkout, _lock: (checkout / ".git").unlink(),
}


_WAY_OUT = {
    "deleted": "`git worktree remove`",
    "locked": "the folder, its .git and everything in it is readable",
    "without a link to git": "`git worktree repair`",
}


@pytest.mark.parametrize("state", list(_OUT_OF_REACH))
def test_a_rebase_in_a_checkout_out_of_reach_still_holds_its_branch(
    project: _DefaultProject, warnings: list[str], lock: Callable[[Path], None], state: str
) -> None:
    old = project.git(project.main, "rev-parse", "main")
    checkout = _rebasing_checkout(project, "main")
    _OUT_OF_REACH[state](checkout, lock)

    for number in range(2):
        project.commit(project.run, f"work{number}.txt", "landed\n")
        assert not project.land(remote=False).fast_forwarded

    assert project.git(project.main, "rev-parse", "main") == old
    (told,) = [line for line in warnings if str(checkout) in line and "CRITICAL" not in line]
    assert _WAY_OUT[state] in told
    if state == "deleted":
        project.git(project.run, "worktree", "remove", str(checkout))
        assert project.land(remote=False).fast_forwarded


def test_a_stacked_rebase_holds_every_branch_it_is_going_to_move(
    project: _DefaultProject,
) -> None:
    old = project.git(project.main, "rev-parse", "main")
    checkout = _rebasing_checkout(project, "top", "--update-refs")
    project.commit(project.run, "work.txt", "landed\n")

    assert worktree_lookup(project.main, "main") == (WORKTREE_FOUND, checkout)
    assert not project.land(remote=False).fast_forwarded

    assert project.git(project.main, "rev-parse", "main") == old


def test_a_checkout_that_git_links_with_a_relative_path_is_found(
    project: _DefaultProject,
) -> None:
    checkout = _rebasing_checkout(project, "main")
    entry = project.main / ".git" / "worktrees" / "rebasing"
    relative = Path(os.path.relpath(checkout / ".git", entry))
    (entry / "gitdir").write_text(f"{relative}\n", encoding="utf-8")

    assert worktree_lookup(project.main, "main") == (WORKTREE_FOUND, checkout.resolve())


def test_state_in_the_shared_folder_that_cannot_be_read_is_named_once(
    project: _DefaultProject, warnings: list[str], lock: Callable[[Path], None]
) -> None:
    old = project.git(project.main, "rev-parse", "main")
    _rebasing_checkout(project, "other")
    hidden = project.main / ".git" / "worktrees" / "rebasing" / "rebase-merge" / "head-name"
    lock(hidden)

    for number in range(2):
        project.commit(project.run, f"work{number}.txt", "landed\n")
        assert not project.land(remote=False).fast_forwarded

    assert project.git(project.main, "rev-parse", "main") == old
    (told,) = [line for line in warnings if str(hidden) in line]
    assert "Give your user read access to it" in told
    hidden.chmod(0o600)
    assert project.land(remote=False).fast_forwarded


def test_leftovers_of_a_rebase_in_a_checkout_on_another_branch_hold_nothing(
    project: _DefaultProject,
) -> None:
    checkout = _rebasing_checkout(project, "main")
    project.git(checkout, "symbolic-ref", "HEAD", "refs/heads/elsewhere")
    other = project.base / "other"
    project.git(project.main, "worktree", "add", "-q", "--detach", str(other), "main")
    tip = project.commit(project.run, "work.txt", "landed\n")

    assert project.land(remote=False).fast_forwarded

    assert project.git(project.main, "rev-parse", "main") == tip


@pytest.mark.parametrize(
    "started", [("rebase", "-q", "side"), ("bisect", "start", "HEAD", "HEAD~2")]
)
def test_the_main_checkout_is_named_by_its_own_folder(
    project: _DefaultProject, started: tuple[str, ...]
) -> None:
    project.git(project.main, *started, check=False)
    assert project.git(project.main, "branch", "--show-current") == ""

    assert worktree_lookup(project.main, "main") == (WORKTREE_FOUND, project.main)
