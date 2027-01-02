from __future__ import annotations

import json
import signal
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from loguru import logger

from ralph.config.models import UnifiedConfig
from ralph.git import git_command_queue
from ralph.git.git_run_result import GitRunResult
from ralph.pipeline import open_operation
from ralph.pipeline.auto_integrate_rebase_merge import run_rebase_or_merge
from ralph.project_policy.integration_recovery import recover_interrupted_integration
from ralph.workspace.scope import WorkspaceScope

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(60)]

_MINE = "only here\n"
_LANDED = "from main\n"
_RUBBISH = {
    "nothing at all": "",
    "a sentence": "warning: something is wrong\n",
    "a cut answer": f"100644 {'0' * 40} 0\tbase.t",
}
_KILLED_LANDING = """
import os, signal, sys
from pathlib import Path
from ralph.git import git_command_queue
from ralph.pipeline.auto_integrate_rebase_merge import run_rebase_or_merge

root, opened = Path(sys.argv[1]), Path(sys.argv[2])
ask = git_command_queue.route_run_git

def route(args, **kwargs):
    if opened.exists() if opened.name else not (root / "notes.txt").exists():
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


def _noted(tree: Path) -> list[str]:
    note = Path(_git(tree, "rev-parse", "--absolute-git-dir")) / "ralph-files-taken-away.json"
    return list(json.loads(note.read_text(encoding="utf-8"))) if note.is_file() else []


def _commit(tree: Path, name: str, text: str) -> None:
    (tree / name).write_text(text, encoding="utf-8")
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
    _git(main, "worktree", "add", "-qb", "feature", str(run))
    _commit(main, "notes.txt", _LANDED)
    _commit(run, "own.txt", "own\n")
    (run / "notes.txt").write_text(_MINE, encoding="utf-8")
    return run


@pytest.fixture
def messages() -> Iterator[list[str]]:
    seen: list[str] = []
    sink = logger.add(
        lambda message: seen.append(str(message)), level="WARNING", format="{message}"
    )
    yield seen
    logger.remove(sink)


def _kill_a_landing(root: Path, *, once_open: str = "") -> None:
    opened = f"{_git(root, 'rev-parse', '--absolute-git-dir')}/{once_open}" if once_open else ""
    done = subprocess.run(
        [sys.executable, "-c", _KILLED_LANDING, str(root), opened],
        check=False,
        capture_output=True,
        timeout=50,
    )
    assert done.returncode == -signal.SIGKILL


def _start(root: Path) -> None:
    config = UnifiedConfig.model_validate({"general": {"auto_integrate_target": "main"}})
    recover_interrupted_integration(WorkspaceScope(root), config, lambda: None)


def _notes(root: Path) -> str | None:
    place = root / "notes.txt"
    return place.read_text(encoding="utf-8") if place.exists() else None


def test_the_next_start_puts_the_file_back(root: Path) -> None:
    _kill_a_landing(root)
    assert _notes(root) is None

    _start(root)

    assert _notes(root) == _MINE


def _conflict(root: Path) -> None:
    _commit(root.parent / "main", "base.txt", "main\n")
    _commit(root, "base.txt", "run\n")


def _land(root: Path) -> None:
    run_rebase_or_merge(root, "main", None)


@pytest.mark.parametrize("settles", [_start, _land])
def test_the_file_comes_back_once_an_open_rebase_is_given_up(
    root: Path, settles: Callable[[Path], None]
) -> None:
    _conflict(root)
    _kill_a_landing(root, once_open="rebase-merge")
    _start(root)
    assert _notes(root) == _LANDED
    _git(root, "rebase", "--abort")
    assert _notes(root) is None

    settles(root)

    assert _notes(root) == _MINE


def test_both_versions_are_named_once_an_open_rebase_is_finished(
    root: Path, messages: list[str]
) -> None:
    _conflict(root)
    _kill_a_landing(root, once_open="rebase-merge")
    _start(root)
    (root / "base.txt").write_text("both\n", encoding="utf-8")
    _git(root, "add", "base.txt")
    _git(root, "-c", "core.editor=true", "rebase", "--continue")

    _start(root)

    assert _notes(root) == _LANDED
    assert any("notes.txt: compare with" in message for message in messages)


def test_a_newer_file_at_the_place_stays_and_both_are_named(
    root: Path, messages: list[str]
) -> None:
    _kill_a_landing(root)
    (root / "notes.txt").write_text("newer\n", encoding="utf-8")

    _start(root)
    named = [message for message in messages if "notes.txt: compare with" in message]
    _start(root)

    assert _notes(root) == "newer\n"
    assert len(named) == 1
    assert [message for message in messages if "notes.txt: compare with" in message] == named


def _while_settling_git_gives(answer: str, monkeypatch: pytest.MonkeyPatch) -> None:
    ask = git_command_queue.route_run_git
    settle = open_operation.put_back_files
    settling: list[bool] = []

    def put_back(root: Path) -> None:
        settling.append(True)
        settle(root)
        settling.pop()

    def route(args: Sequence[str], **kwargs: object) -> GitRunResult:
        if not settling:
            return ask(args, **kwargs)
        if answer == "hangs":
            raise subprocess.TimeoutExpired("git", 1)
        if answer == "fails":
            return GitRunResult(args=tuple(args), returncode=128, stdout="", stderr="broken")
        return GitRunResult(args=tuple(args), returncode=0, stdout=_RUBBISH[answer], stderr="")

    monkeypatch.setattr(open_operation, "put_back_files", put_back)
    monkeypatch.setattr(git_command_queue, "route_run_git", route)


@pytest.mark.parametrize("settles", [_start, _land])
@pytest.mark.parametrize("answer", ["fails", "hangs", *_RUBBISH])
@pytest.mark.parametrize("tracked", [False, True])
def test_without_an_answer_from_git_the_note_waits_for_a_later_start(
    root: Path,
    messages: list[str],
    monkeypatch: pytest.MonkeyPatch,
    settles: Callable[[Path], None],
    answer: str,
    tracked: bool,
) -> None:
    _conflict(root)
    _kill_a_landing(root)
    if tracked:
        _commit(root, "notes.txt", _LANDED)
        (root / "notes.txt").unlink()
    with monkeypatch.context() as broken:
        _while_settling_git_gives(answer, broken)

        settles(root)

        assert _notes(root) is None
        assert _noted(root) == ["notes.txt"]
        (copy,) = (root.parent / "main/.git/ralph-saved-files").glob("*/notes.txt")
        assert copy.read_text(encoding="utf-8") == _MINE
    messages.clear()

    _start(root)

    assert _notes(root) == (None if tracked else _MINE)
    assert _noted(root) == []
    assert any("notes.txt: compare with" in message for message in messages) is tracked


def test_another_working_copy_does_not_get_the_file(root: Path) -> None:
    other = root.parent / "other"
    _git(root.parent / "main", "worktree", "add", "-qb", "other", str(other), "feature")
    _kill_a_landing(root)

    _start(other)

    assert _notes(other) is None


def test_a_file_that_the_user_deletes_later_stays_deleted(root: Path) -> None:
    _kill_a_landing(root)
    _start(root)
    (root / "notes.txt").unlink()

    _start(root)

    assert _notes(root) is None


@pytest.mark.parametrize("ignored", [False, True])
@pytest.mark.parametrize("conflict", [False, True])
def test_a_file_stays_and_the_landing_waits_when_taking_it_away_cannot_be_noted(
    root: Path,
    messages: list[str],
    monkeypatch: pytest.MonkeyPatch,
    ignored: bool,
    conflict: bool,
) -> None:
    def _no_space(*_args: object) -> None:
        raise OSError("no space left")

    if ignored:
        _commit(root, ".gitignore", "notes.txt\n")
    if conflict:
        _conflict(root)
    before = _git(root, "rev-parse", "HEAD")
    with monkeypatch.context() as full:
        full.setattr("ralph.git._files_taken_away.write_whole_text", _no_space)

        _land(root)

        assert _notes(root) == _MINE
        assert _git(root, "rev-parse", "HEAD") == before
        assert any("could not be noted: no space left" in message for message in messages)
    if not conflict:
        _land(root)
        assert _notes(root) == _LANDED


@pytest.mark.parametrize("damaged", [b"", b'{"notes.t', b"[]", b'{"a": "\xff"}'])
def test_a_damaged_note_is_named_once_and_does_not_block_later_landings(
    root: Path, messages: list[str], damaged: bytes
) -> None:
    _kill_a_landing(root)
    git_folder = Path(_git(root, "rev-parse", "--absolute-git-dir"))
    note = git_folder / "ralph-files-taken-away.json"
    note.write_bytes(damaged)

    for _ in range(2):
        _start(root)

    (named,) = [message for message in messages if "does not say any more" in message]
    kept = git_folder / "ralph-files-taken-away.damaged"
    assert str(kept) in named
    assert str(root.parent / "main" / ".git" / "ralph-saved-files") in named
    assert kept.read_bytes() == damaged
    (root / "notes.txt").write_text(_MINE, encoding="utf-8")
    _land(root)
    assert _notes(root) == _LANDED
