from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from loguru import logger

from ralph.git import git_command_queue, no_longer_ignored
from ralph.git.git_run_result import GitRunResult
from ralph.git.merge import fast_forward_via_worktree, merge_target_into_current, reset_keep
from ralph.git.operations import has_uncommitted_changes, stage_all, stage_files
from ralph.git.proposal_seal import seal_pending
from ralph.git.rebase.rebase import rebase_onto

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(30)]

_PRIVATE = "MADE_UP=not-a-secret\n"
_RULES = ".env\nprivate/\nlinked\n"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ("git", *args), cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def _staged(root: Path) -> set[str]:
    return set(_git(root, "diff", "--cached", "--name-only", "--no-renames").splitlines())


def _commit(root: Path, message: str) -> None:
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", message)


@pytest.fixture
def shown() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(str(message)), level="WARNING")
    yield lines
    logger.remove(sink)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    project = tmp_path / uuid4().hex
    (project / "sub").mkdir(parents=True)
    _git(project, "init", "-qb", "main")
    _git(project, "config", "user.name", "Ralph Test")
    _git(project, "config", "user.email", "test@ralph.internal")
    (project / ".git/info/exclude").write_text(".agent/\n", encoding="utf-8")
    (project / ".gitignore").write_text(_RULES, encoding="utf-8")
    (project / "sub/.gitignore").write_text("local.txt\n", encoding="utf-8")
    _commit(project, "base")
    _git(project, "switch", "-qc", "incoming")
    (project / ".gitignore").write_text("", encoding="utf-8")
    (project / "sub/.gitignore").write_text("*\n!.gitignore\n!local.txt\n", encoding="utf-8")
    _commit(project, "ignore less")
    _git(project, "switch", "-q", "main")
    (project / ".env").write_text(_PRIVATE, encoding="utf-8")
    (project / "sub/local.txt").write_text(_PRIVATE, encoding="utf-8")
    (project / "private").mkdir()
    for number in range(5):
        (project / f"private/{number}.txt").write_text(_PRIVATE, encoding="utf-8")
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside/key.txt").write_text(_PRIVATE, encoding="utf-8")
    (project / "linked").symlink_to(tmp_path / "outside")
    return project


_HIDDEN = {".env", "linked", "sub/local.txt", *(f"private/{number}.txt" for number in range(5))}


def _update(root: Path) -> None:
    assert fast_forward_via_worktree(root, _git(root, "rev-parse", "incoming"))


def _own_commit(root: Path) -> None:
    (root / "own.txt").write_text("own\n", encoding="utf-8")
    _git(root, "add", "own.txt")
    _git(root, "commit", "-qm", "own")


def _rebase(root: Path) -> None:
    _own_commit(root)
    rebase_onto("incoming", repo_root=root)


def _merge(root: Path) -> None:
    _own_commit(root)
    assert merge_target_into_current(root, "incoming").outcome == "success"


def _reset(root: Path) -> None:
    reset_keep(root, _git(root, "rev-parse", "incoming"))


@pytest.mark.parametrize("update", [_update, _rebase, _merge, _reset])
def test_files_that_an_update_makes_visible_stay_out_of_every_commit(
    root: Path, shown: list[str], update: Callable[[Path], None]
) -> None:
    update(root)
    assert (root / ".gitignore").read_text(encoding="utf-8") == ""
    assert not has_uncommitted_changes(root)
    (root / "new.txt").write_text("of this run\n", encoding="utf-8")

    stage_all(root)
    stage_all(root)
    sealed = seal_pending(root, "run", 1)

    assert _staged(root) == {"new.txt"}
    assert not _HIDDEN & set(_git(root, "ls-tree", "-r", "--name-only", sealed.ref).splitlines())
    assert (root / ".env").read_text(encoding="utf-8") == _PRIVATE
    assert (root / "linked").is_symlink()
    assert (root.parent / "outside/key.txt").read_text(encoding="utf-8") == _PRIVATE
    told = [line for line in shown if "ignored these files" in line]
    assert len(told) == 1, shown
    assert "private/ (5 files)" in told[0]
    assert "git commit" in told[0]


def test_a_file_that_an_agent_staged_or_listed_stays_out_and_its_version_is_kept(
    root: Path,
) -> None:
    _update(root)
    _git(root, "add", "-A")
    (root / ".env").write_text("changed later\n", encoding="utf-8")

    stage_files(root, [".env", "private", "sub/local.txt"])
    assert _staged(root) == set()
    (root / ".env").write_text(_PRIVATE, encoding="utf-8")
    _git(root, "add", ".env")
    (root / ".env").write_text("on disk\n", encoding="utf-8")
    stage_all(root)

    assert _staged(root) == set()
    assert (root / ".env").read_text(encoding="utf-8") == "on disk\n"
    kept = _git(root, "for-each-ref", "--format=%(refname)", "refs/ralph-kept/left-out/")
    assert _git(root, "show", f"{kept.splitlines()[-1]}:staged/.env") + "\n" == _PRIVATE


def test_a_file_that_a_person_committed_is_a_normal_file_again(root: Path) -> None:
    _update(root)
    stage_all(root)
    _git(root, "add", "--", ".env")
    _git(root, "commit", "-qm", "on purpose")
    (root / ".env").write_text("changed\n", encoding="utf-8")

    stage_all(root)

    assert _staged(root) == {".env"}


def test_files_stay_out_after_ralph_was_killed_during_an_update(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask = git_command_queue.route_run_git

    def killed(args: Sequence[str], **kwargs: object) -> GitRunResult:
        answer = ask(args, **kwargs)
        if "--ff-only" in args:
            raise KeyboardInterrupt
        return answer

    with monkeypatch.context() as during, pytest.raises(KeyboardInterrupt):
        during.setattr(git_command_queue, "route_run_git", killed)
        during.setattr(no_longer_ignored, "files_to_leave_out", lambda _root: frozenset())
        fast_forward_via_worktree(root, _git(root, "rev-parse", "incoming"))
    _git(root, "add", "-A")

    stage_all(root)

    assert _staged(root) == set()


@pytest.mark.parametrize("answer", ["", "## main", "## main\0!! .en"])
def test_an_update_waits_when_git_does_not_say_what_it_ignores(
    root: Path, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    ask = git_command_queue.route_run_git
    head = _git(root, "rev-parse", "HEAD")

    def route(args: Sequence[str], **kwargs: object) -> GitRunResult:
        if "--ignored=traditional" in args:
            return GitRunResult(args=tuple(args), returncode=0, stdout=answer, stderr="")
        return ask(args, **kwargs)

    monkeypatch.setattr(git_command_queue, "route_run_git", route)

    assert not fast_forward_via_worktree(root, _git(root, "rev-parse", "incoming"))
    assert merge_target_into_current(root, "incoming").outcome == "conflict"
    assert _git(root, "rev-parse", "HEAD") == head


def test_without_a_usable_record_no_new_file_is_staged(root: Path, shown: list[str]) -> None:
    _update(root)
    record = next((root / ".git").glob("ralph-no-longer-ignored*"))
    record.write_text("damaged", encoding="utf-8")
    (root / "new.txt").write_text("new\n", encoding="utf-8")
    (root / ".gitignore").write_text("changed\n", encoding="utf-8")
    _git(root, "add", ".env")

    stage_all(root)

    assert _staged(root) == {".gitignore"}
    assert any(str(record) in line for line in shown)


def test_nothing_is_asked_when_no_file_is_held_back(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (root / "new.txt").write_text("new\n", encoding="utf-8")
    asked: list[tuple[str, ...]] = []
    ask = git_command_queue.route_run_git

    def route(args: Sequence[str], **kwargs: object) -> GitRunResult:
        asked.append(tuple(args))
        return ask(args, **kwargs)

    monkeypatch.setattr(git_command_queue, "route_run_git", route)
    stage_all(root)

    assert _staged(root) == {"new.txt"}
    assert not [args for args in asked if "--branch" in args]
