from __future__ import annotations

import json
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from loguru import logger

from ralph.config.models import UnifiedConfig
from ralph.git.saved_local_files import save_files
from ralph.pipeline.auto_integrate_rebase_merge import run_rebase_or_merge
from ralph.project_policy.integration_recovery import recover_interrupted_integration
from ralph.workspace.scope import WorkspaceScope

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(60)]

_MINE = "only here\n"
_LANDED = "from main\n"
_FILE = "kept/notes.txt"
_KILLED_LANDING = """
import os, signal, sys
from pathlib import Path
from ralph.git import git_command_queue
from ralph.pipeline.auto_integrate_rebase_merge import run_rebase_or_merge

root = Path(sys.argv[1])
ask = git_command_queue.route_run_git

def route(args, **kwargs):
    if not (root / "kept/notes.txt").exists():
        os.kill(os.getpid(), signal.SIGKILL)
    return ask(args, **kwargs)

git_command_queue.route_run_git = route
run_rebase_or_merge(root, "main", None)
"""


def _git(at: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=at, check=True, capture_output=True, text=True, timeout=20
    )
    return done.stdout.strip()


def _write(file: Path, text: str) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")


def _commit(tree: Path, name: str, text: str) -> None:
    _write(tree / name, text)
    _git(tree, "add", "-f", name)
    _git(tree, "commit", "-qm", f"change {name}")


@pytest.fixture
def root(tmp_path: Path) -> Path:
    project = tmp_path / uuid4().hex
    main = project / "main"
    run = project / "run"
    main.mkdir(parents=True)
    _git(main, "init", "-qb", "main")
    _git(main, "config", "user.name", "Ralph Test")
    _git(main, "config", "user.email", "test@ralph.internal")
    _commit(main, "base.txt", "base\n")
    _commit(main, "inside/readme.txt", "tracked\n")
    _git(main, "worktree", "add", "-qb", "feature", str(run))
    _commit(run, "own.txt", "own\n")
    return run


@pytest.fixture
def messages() -> Iterator[list[str]]:
    seen: list[str] = []
    sink = logger.add(
        lambda message: seen.append(str(message)), level="WARNING", format="{message}"
    )
    yield seen
    logger.remove(sink)


def _start(root: Path) -> None:
    config = UnifiedConfig.model_validate({"general": {"auto_integrate_target": "main"}})
    recover_interrupted_integration(WorkspaceScope(root), config, lambda: None)


def _land(root: Path) -> None:
    run_rebase_or_merge(root, "main", None)


def _conflict(root: Path) -> None:
    _commit(root.parent / "main", "base.txt", "main\n")
    _commit(root, "base.txt", "run\n")


def _kill_a_landing(root: Path) -> None:
    _commit(root.parent / "main", _FILE, _LANDED)
    _write(root / _FILE, _MINE)
    done = subprocess.run(
        [sys.executable, "-c", _KILLED_LANDING, str(root)],
        check=False,
        capture_output=True,
        timeout=50,
    )
    assert done.returncode == -signal.SIGKILL


def _saved_copy(root: Path) -> Path:
    (copy,) = (root.parent / "main/.git/ralph-saved-files").glob(f"*/{_FILE}")
    return copy


def _seen(folder: Path) -> dict[str, tuple[int, str]]:
    return {
        str(place.relative_to(folder)): (place.stat().st_mtime_ns, place.read_text("utf-8"))
        for place in folder.rglob("*")
        if place.is_file()
    }


def _goal(root: Path, kind: str) -> Path:
    goal = {"outside": root.parent / "outside", "inside": root / "inside"}.get(kind)
    if goal is None:
        return root.parent / "nowhere"
    goal.mkdir(exist_ok=True)
    return goal


@pytest.mark.parametrize("same_file", [False, True])
@pytest.mark.parametrize("kind", ["outside", "inside", "dangling"])
def test_a_file_is_not_put_back_through_a_folder_that_became_a_link(
    root: Path, messages: list[str], kind: str, same_file: bool
) -> None:
    _kill_a_landing(root)
    goal = _goal(root, kind)
    if same_file and kind != "dangling":
        _write(goal / "notes.txt", _MINE)
    shutil.rmtree(root / "kept", ignore_errors=True)
    (root / "kept").symlink_to(goal)
    before = _seen(goal)

    _start(root)

    assert (root / "kept").readlink() == goal
    assert _seen(goal) == before
    assert goal.exists() is (kind != "dangling")
    assert _saved_copy(root).read_text(encoding="utf-8") == _MINE
    (named,) = [message for message in messages if f"{_FILE}: compare with" in message]
    assert str(root / _FILE) in named
    assert str(_saved_copy(root)) in named
    assert "a folder above it is a link now" in named


@pytest.mark.parametrize("kind", ["outside", "dangling"])
def test_a_link_at_the_place_of_the_file_stays(root: Path, messages: list[str], kind: str) -> None:
    _kill_a_landing(root)
    goal = _goal(root, kind) / "notes.txt"
    if kind == "outside":
        _write(goal, "private\n")
    _write(root / "kept/other.txt", "")
    (root / _FILE).symlink_to(goal)

    _start(root)

    assert (root / _FILE).readlink() == goal
    assert goal.exists() is (kind == "outside")
    assert kind == "dangling" or goal.read_text(encoding="utf-8") == "private\n"
    assert _saved_copy(root).read_text(encoding="utf-8") == _MINE
    assert any(f"{_FILE}: compare with" in message for message in messages)


def test_the_copy_stays_when_an_incoming_commit_makes_the_folder_a_link(
    root: Path, messages: list[str]
) -> None:
    main = root.parent / "main"
    _write(root / _FILE, _MINE)
    _commit(main, "inside/notes.txt", _MINE)
    (main / "kept").symlink_to("inside")
    _git(main, "add", "kept")
    _git(main, "commit", "-qm", "link")

    _land(root)

    assert (root / "kept").is_symlink()
    assert _saved_copy(root).read_text(encoding="utf-8") == _MINE
    (named,) = [message for message in messages if f"{_FILE}: compare with" in message]
    assert str(root / _FILE) in named
    assert str(_saved_copy(root)) in named


@pytest.mark.parametrize("conflict", [False, True])
def test_a_local_link_makes_way_for_an_incoming_folder_as_a_link(
    root: Path, conflict: bool
) -> None:
    goal = _goal(root, "outside")
    _write(goal / "notes.txt", _MINE)
    before = _seen(goal)
    (root / "kept").symlink_to(goal)
    _commit(root.parent / "main", _FILE, _LANDED)
    if conflict:
        _conflict(root)

    _land(root)

    assert _seen(goal) == before
    if conflict:
        assert (root / "kept").readlink() == goal
    else:
        assert (root / _FILE).read_text(encoding="utf-8") == _LANDED
        (copy,) = (root.parent / "main/.git/ralph-saved-files").glob("*/kept")
        assert copy.readlink() == goal


@pytest.mark.parametrize("there", [False, True])
def test_nothing_is_written_through_a_note_that_is_a_link(
    root: Path, messages: list[str], there: bool
) -> None:
    _kill_a_landing(root)
    note = Path(_git(root, "rev-parse", "--absolute-git-dir")) / "ralph-files-taken-away.json"
    goal = root.parent / "note.json"
    content = note.read_text(encoding="utf-8")
    assert json.loads(content)
    note.unlink()
    if there:
        _write(goal, content)
    note.symlink_to(goal)

    _start(root)
    _write(root / _FILE, _MINE)
    _land(root)

    assert goal.exists() is there
    assert not there or goal.read_text(encoding="utf-8") == content
    assert _saved_copy(root).read_text(encoding="utf-8") == _MINE
    assert any("does not say any more" in message for message in messages)


def test_a_file_is_not_taken_away_through_a_folder_that_just_became_a_link(
    root: Path, messages: list[str]
) -> None:
    goal = _goal(root, "outside")
    _write(root / _FILE, _MINE)
    saved = save_files(root, [_FILE])
    (root / "kept").rename(root / "moved")
    _write(goal / "notes.txt", _MINE)
    (root / "kept").symlink_to(goal)
    before = _seen(goal)

    with saved.taken_away() as stayed:
        during = _seen(goal)

    assert during == before == _seen(goal)
    assert stayed == {_FILE}
    assert any("a folder above it is a link now" in message for message in messages)


def test_a_landing_waits_while_the_folder_for_saved_files_is_a_link(
    root: Path, messages: list[str]
) -> None:
    goal = _goal(root, "outside")
    store = root.parent / "main/.git/ralph-saved-files"
    store.symlink_to(goal)
    _commit(root.parent / "main", _FILE, _LANDED)
    _write(root / _FILE, _MINE)

    _land(root)
    _start(root)

    assert list(goal.iterdir()) == []
    assert (root / _FILE).read_text(encoding="utf-8") == _MINE
    assert any(f"{store} is a link" in message for message in messages)


@pytest.mark.parametrize("there", [False, True])
def test_a_landing_waits_while_the_folder_for_files_on_the_move_is_a_link(
    root: Path, messages: list[str], there: bool
) -> None:
    goal = root.parent / "outside"
    if there:
        _write(goal / "private.txt", _MINE)
    folder = Path(_git(root, "rev-parse", "--absolute-git-dir")) / "ralph-moved-away"
    folder.symlink_to(goal)
    _commit(root.parent / "main", _FILE, _LANDED)
    _write(root / _FILE, _MINE)
    before = _seen(goal)

    _land(root)
    _start(root)

    assert goal.exists() is there
    assert _seen(goal) == before
    assert (root / _FILE).read_text(encoding="utf-8") == _MINE
    assert any(f"{folder} is a link" in message for message in messages)


@pytest.mark.parametrize("content", [_MINE, "different\n"])
def test_an_old_leftover_behind_a_link_stays(root: Path, content: str) -> None:
    _kill_a_landing(root)
    goal = _goal(root, "outside")
    _write(goal / ".ralph-aside-0123456789abcdef-4711", content)
    shutil.rmtree(root / "kept", ignore_errors=True)
    (root / "kept").symlink_to(goal)
    before = _seen(goal)

    _start(root)

    assert _seen(goal) == before
