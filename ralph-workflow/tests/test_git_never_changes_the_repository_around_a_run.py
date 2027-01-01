from __future__ import annotations

import io
import os
import shlex
import shutil
import subprocess
from typing import TYPE_CHECKING

import pytest
from loguru import logger
from rich.console import Console

from ralph.agents.timeout_clock import SystemClock
from ralph.cli.commands.run import run_pipeline
from ralph.config.general_config import GeneralConfig
from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.git.operations import GitOperationError, find_repo_root, push, stage_all
from ralph.git.rebase.rebase import rebase_onto
from ralph.git.rebase.rebase_operation_error import RebaseOperationError
from ralph.git.subprocess_runner import GitRunOptions, run_git
from ralph.pipeline.auto_integrate import auto_integrate_after_commit
from ralph.pipeline.integration_attempt_ledger import AttemptLedger
from ralph.pipeline.integration_ladder import (
    default_file_quarantine,
    default_git_plumbing,
    last_resort_recovery,
)
from ralph.pipeline.integration_observation import InProgressKind
from ralph.pipeline.rebase_state import RebaseState
from ralph.workspace.scope import WorkspaceScope
from tests._integration_ladder_fakes import (
    _SIG,
    _seed_budget,
    _seed_salvage,
    _seed_terminal_rungs,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

pytestmark = pytest.mark.subprocess_e2e

_NOTE = ".agent/repository-of-the-run"

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_note_is_not_replaced_when_git_is_lost_right_after_the_check": (
        "the start now has a second check, which also refuses a folder whose .git is gone; the "
        "test lets both checks pass, so it still reaches the code that must not replace the note"
    ),
}


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ("git", *args), cwd=root, check=True, capture_output=True, text=True
    ).stdout


def _commit(root: Path, name: str, content: str) -> str:
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(content, encoding="utf-8")
    _git(root, "add", "--", name)
    _git(root, "commit", "--quiet", "-m", name)
    return _git(root, "rev-parse", "HEAD").strip()


def _note(root: Path, repository: str) -> None:
    (root / _NOTE).parent.mkdir(parents=True, exist_ok=True)
    (root / _NOTE).write_text(repository, encoding="utf-8")


def _inner(outer: Path) -> Path:
    inner = outer / "inner"
    shutil.copytree(outer / ".git", inner / ".git")
    _git(inner, "reset", "--quiet", "--hard")
    return inner


def _everything(outer: Path) -> tuple[str, str, str]:
    refs = _git(outer, "for-each-ref", "--format=%(refname) %(objectname)")
    return refs, _git(outer, "status", "--porcelain=v2"), (outer / "app.txt").read_text()


@pytest.fixture
def outer(tmp_git_repo: Path) -> Path:
    _git(tmp_git_repo, "branch", "-M", "main")
    _commit(tmp_git_repo, "app.txt", "base\n")
    _commit(tmp_git_repo, ".gitignore", ".worktrees/\n.agent/\n")
    return tmp_git_repo


@pytest.fixture
def lost(outer: Path) -> Path:
    folder = outer / ".worktrees" / "run"
    _git(outer, "worktree", "add", "--quiet", "-b", "feature", str(folder))
    _commit(folder, "app.txt", "feature\n")
    (folder / "work.txt").write_text("not committed\n", encoding="utf-8")
    (outer / "app.txt").write_text("the user's own work\n", encoding="utf-8")
    (folder / ".git").unlink()
    return folder


def _last_resort(root: Path, tip: str) -> str:
    ledger = AttemptLedger(root)
    _seed_terminal_rungs(ledger)
    _seed_salvage(ledger)
    _seed_budget(ledger)
    return last_resort_recovery(
        root,
        git=default_git_plumbing(),
        fs=default_file_quarantine(),
        ledger=ledger,
        state_dir=root / ".agent",
        clock=SystemClock(),
        feature_tip=tip,
        target="main",
        branch="feature",
        decided_signature=_SIG,
        fresh_signature=_SIG,
    ).outcome


def test_the_last_resort_leaves_the_repository_around_a_lost_worktree_alone(
    outer: Path, lost: Path
) -> None:
    before = _everything(outer)
    shown: list[str] = []
    sink = logger.add(lambda message: shown.append(str(message)), level="WARNING")
    try:
        outcome = _last_resort(lost, _git(outer, "rev-parse", "feature").strip())
    finally:
        logger.remove(sink)

    assert _everything(outer) == before
    assert outcome == "failed"
    assert (lost / "work.txt").read_text(encoding="utf-8") == "not committed\n"
    message = next(line for line in shown if "`git reset`" in line)
    assert str(lost) in message
    assert f"git -C {outer} worktree repair" in message


def test_an_integration_changes_nothing_around_a_lost_worktree(outer: Path, lost: Path) -> None:
    before = _everything(outer)
    config = UnifiedConfig(
        general=GeneralConfig(
            auto_integrate_enabled=True,
            auto_integrate_target="main",
            auto_integrate_remote_enabled=False,
        )
    )

    for _tick in range(2):
        auto_integrate_after_commit(config, WorkspaceScope(lost), RebaseState())

        assert _everything(outer) == before
    assert (lost / "work.txt").read_text(encoding="utf-8") == "not committed\n"


def test_no_changing_command_reaches_the_repository_around_a_lost_worktree(
    outer: Path, lost: Path
) -> None:
    tip = _git(outer, "rev-parse", "feature").strip()
    before = _everything(outer)

    for command in (
        ("-c", "core.hooksPath=/dev/null", "reset", "--hard", tip),
        ("add", "--all"),
        ("commit", "--quiet", "-am", "taken from the user"),
        ("update-ref", "refs/heads/main", tip),
        ("symbolic-ref", "HEAD", "refs/heads/feature"),
        ("stash", "push", "--include-untracked"),
        ("push", ".", "main:refs/heads/copy"),
        ("branch", "copy"),
    ):
        result = run_git(command, cwd=lost, label="test")
        assert result.returncode == 128
        assert "brings the .git back" in result.stderr
    with pytest.raises(subprocess.CalledProcessError):
        run_git(("clean", "-fd"), cwd=lost, label="test", options=GitRunOptions(check=True))
    with pytest.raises(RebaseOperationError):
        rebase_onto("feature", repo_root=lost)

    assert _everything(outer) == before


def test_the_command_in_the_message_brings_the_worktree_back(outer: Path, lost: Path) -> None:
    said = run_git(("add", "--all"), cwd=lost, label="test").stderr
    command = said.partition("`git add`: ")[2].partition("`")[2].partition("`")[0]

    subprocess.run(shlex.split(command), check=True, capture_output=True)

    assert run_git(("add", "--all"), cwd=lost, label="test").returncode == 0
    assert _git(lost, "status", "--porcelain") == "A  work.txt\n"


def test_git_files_of_the_user_stay_when_the_worktree_is_lost(outer: Path, lost: Path) -> None:
    (outer / ".git" / "MERGE_HEAD").write_text("the user's merge\n", encoding="utf-8")
    lock = outer / ".git" / "index.lock"
    lock.touch()
    os.utime(lock, (0, 0))
    plumbing = default_git_plumbing()

    assert not plumbing.remove_operation_state(lost, InProgressKind.MERGE)
    assert plumbing.remove_stale_locks(lost) == ()
    assert run_git(("rev-parse", "--git-path", "index"), cwd=lost, label="test").stdout == ""

    assert (outer / ".git" / "MERGE_HEAD").read_text(encoding="utf-8") == "the user's merge\n"
    assert lock.exists()


@pytest.mark.parametrize("below", ["", "deeper"])
def test_no_command_takes_the_repository_around_a_lost_worktree_for_its_own(
    outer: Path, lost: Path, below: str
) -> None:
    folder = lost / below
    folder.mkdir(exist_ok=True)

    with pytest.raises(GitOperationError) as refused:
        find_repo_root(folder)

    assert str(lost) in str(refused.value)
    subprocess.run(shlex.split(str(refused.value).split("`")[1]), check=True, capture_output=True)
    assert find_repo_root(folder) == lost


def _start(root: Path, monkeypatch: pytest.MonkeyPatch, config: Path | None) -> tuple[int, str]:
    monkeypatch.chdir(root)
    out = io.StringIO()
    context = make_display_context(
        console=Console(file=out, force_terminal=False, width=400, color_system=None), env={}
    )
    exit_code = run_pipeline(config_path=config, display_context=context)
    return exit_code, " ".join(out.getvalue().split())


def test_a_run_does_not_start_in_a_lost_worktree(
    outer: Path, lost: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = lost / ".agent" / "checkpoint.json"
    state.parent.mkdir(exist_ok=True)
    state.write_text("saved", encoding="utf-8")
    config = lost / "ralph-workflow.toml"
    config.write_text("", encoding="utf-8")
    before = _everything(outer)

    exit_code, said = _start(lost, monkeypatch, config)

    assert exit_code == 2
    assert "its .git is missing" in said
    assert state.read_text(encoding="utf-8") == "saved"
    assert _everything(outer) == before


def test_a_start_notes_the_repository_before_anything_else(
    outer: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inner = _inner(outer)
    broken = outer.parent / "broken.toml"
    broken.write_text("[general\n", encoding="utf-8")
    assert _start(inner, monkeypatch, broken)[0] == 1
    assert not (inner / ".agent").exists()
    (inner / "PROMPT.md").write_text("Do it.\n", encoding="utf-8")
    assert _start(inner, monkeypatch, broken)[0] == 1
    (inner / ".git").rename(inner / "gone")

    exit_code, said = _start(inner, monkeypatch, broken)

    assert exit_code == 2
    assert "belongs to the repository in" in said
    assert (inner / _NOTE).read_text(encoding="utf-8") == "."


def test_a_note_is_not_replaced_when_git_is_lost_right_after_the_check(
    outer: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = outer / "run"
    _note(folder, ".")
    broken = outer.parent / "broken.toml"
    broken.write_text("[general\n", encoding="utf-8")
    monkeypatch.setattr("ralph.cli.commands.run.not_the_own_repository", lambda _folder: "")
    monkeypatch.setattr("ralph.cli.commands.run.why_a_project_cannot_run_in", lambda _folder: "")

    assert _start(folder, monkeypatch, broken)[0] == 1

    assert (folder / _NOTE).read_text(encoding="utf-8") == "."


def test_nothing_is_pushed_from_the_repository_around_a_run(outer: Path) -> None:
    published = outer.parent / "published.git"
    _git(outer.parent, "init", "--quiet", "--bare", str(published))
    _git(outer, "remote", "add", "origin", str(published))
    inner = _inner(outer)
    _note(inner, ".")
    (inner / ".git" / "HEAD").write_text("", encoding="utf-8")

    with pytest.raises(GitOperationError):
        push(inner, "origin", "main")

    assert _git(published, "for-each-ref") == ""


def test_a_worktree_that_git_forgot_is_protected_by_the_note_of_its_run(
    outer: Path, lost: Path
) -> None:
    _git(outer, "worktree", "prune")
    _note(lost, ".")
    before = _everything(outer)

    refused = run_git(("reset", "--hard", "HEAD~1"), cwd=lost, label="test")

    assert refused.returncode == 128
    assert f"delete {lost / _NOTE}" in refused.stderr
    with pytest.raises(GitOperationError):
        find_repo_root(lost)
    assert _everything(outer) == before


def _remove(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()


@pytest.mark.parametrize(
    ("part", "content"),
    [
        ("", None),
        ("HEAD", None),
        ("HEAD", ""),
        ("HEAD", "\0\0\0\0"),
        ("objects", None),
        ("refs", None),
        ("refs", "a file"),
    ],
)
def test_a_git_folder_that_git_rejects_does_not_lead_to_the_repository_around_it(
    outer: Path, part: str, content: str | None
) -> None:
    inner = _inner(outer)
    _note(inner, ".")
    _remove(inner / ".git" / part)
    if content is not None:
        (inner / ".git" / part).write_text(content, encoding="utf-8")
    before = _everything(outer)

    assert run_git(("reset", "--hard", "HEAD~1"), cwd=inner, label="test").returncode == 128
    with pytest.raises(GitOperationError):
        stage_all(inner)

    assert _everything(outer) == before


@pytest.mark.parametrize("damaged", [b"", b"\xff\xfe", b"/somewhere", b"../../elsewhere"])
def test_a_damaged_note_is_a_reason_and_not_an_error(outer: Path, damaged: bytes) -> None:
    folder = outer / "project"
    _note(folder, "")
    (folder / _NOTE).write_bytes(damaged)

    refused = run_git(("add", "--all"), cwd=folder, label="test")

    assert refused.returncode == 128
    assert f"{folder / _NOTE}, which says" in refused.stderr
    assert "is damaged" in refused.stderr


def test_a_bare_repository_around_a_lost_worktree_stays_as_it_is(outer: Path) -> None:
    bare = outer.parent / "bare.git"
    _git(outer.parent, "clone", "--quiet", "--bare", str(outer), str(bare))
    _git(bare, "worktree", "add", "--quiet", "-b", "feature", "run")
    (bare / "run" / ".git").unlink()
    before = _git(bare, "for-each-ref")

    refused = run_git(("update-ref", "HEAD", "HEAD~1"), cwd=bare / "run", label="test")

    assert "is a worktree of" in refused.stderr
    assert _git(bare, "for-each-ref") == before


def _works(folder: Path) -> None:
    result = run_git(("symbolic-ref", "refs/ralph/works", "HEAD"), cwd=folder, label="test")
    assert result.returncode == 0, result.stderr


def test_subfolder_projects_can_be_moved_copied_and_split(outer: Path) -> None:
    project = outer / "a" / "deep" / "project"
    _note(project, "../../..")
    _works(project)
    linked = outer.parent / "link"
    linked.symlink_to(outer)
    _works(linked / "a" / "deep" / "project")
    project.rename(outer / "a" / "project")
    _works(outer / "a" / "project")
    _git(outer / "a", "init", "--quiet")
    _works(outer / "a" / "project")
    shutil.copytree(outer, outer.parent / "copy")
    _works(outer.parent / "copy" / "a" / "project")
    outer.rename(outer.parent / "moved")
    _works(outer.parent / "moved" / "a" / "project")


def test_repositories_of_their_own_can_be_moved_and_have_old_layouts(outer: Path) -> None:
    inner = _inner(outer)
    _note(inner, "..")
    _works(inner)
    _note(inner, ".")
    moved = inner.rename(outer / "elsewhere")
    _works(moved)
    head = moved / ".git" / "HEAD"
    branch = head.read_text(encoding="utf-8").partition(": ")[2].strip()
    _git(moved, "pack-refs", "--all")
    head.unlink()
    head.symlink_to(branch)
    _works(moved)
    linked = outer / "linked"
    _note(linked, ".")
    (linked / ".git").symlink_to(moved / ".git")
    _works(linked)


def test_worktrees_can_be_moved_and_belong_to_a_bare_repository(outer: Path) -> None:
    folder = _a_linked_worktree(outer)
    (folder / "deep").mkdir()
    _note(folder / "deep", "..")
    _works(folder / "deep")
    linked = outer / "linked-to-a-worktree"
    _note(linked, ".")
    (linked / ".git").symlink_to(outer / ".git" / "worktrees" / "linked")
    _works(linked)
    _git(outer, "worktree", "move", str(folder), str(outer / "moved"))
    _works(outer / "moved" / "deep")
    project = outer.parent / "project"
    _git(outer.parent, "clone", "--quiet", "--bare", str(outer), str(project / ".bare"))
    (project / ".git").write_text("gitdir: ./.bare\n", encoding="utf-8")
    for folder in (project / "beside", project / ".bare" / "inside"):
        _git(project, "worktree", "add", "--quiet", "--detach", str(folder))
        _note(folder, ".")
        _works(folder)


def test_a_slow_or_missing_git_plays_no_part_in_the_check(
    lost: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))

    result = run_git(("reset", "--hard", "feature"), cwd=lost, label="test")

    assert "its .git is missing" in result.stderr


def _a_subfolder(outer: Path) -> Path:
    _commit(outer, "project/file.txt", "base\n")
    _note(outer / "project", "..")
    return outer / "project"


def _a_new_subfolder(outer: Path) -> Path:
    (outer / "project").mkdir()
    return outer / "project"


def _a_linked_worktree(outer: Path) -> Path:
    folder = outer / ".worktrees" / "linked"
    _git(outer, "worktree", "add", "--quiet", "-b", "linked", str(folder))
    return folder


def _a_submodule(outer: Path) -> Path:
    source = outer.parent / "library"
    _git(outer.parent, "init", "--quiet", "-b", "main", str(source))
    _git(source, "config", "user.name", "Test")
    _git(source, "config", "user.email", "test@example.invalid")
    _commit(source, "file.txt", "base\n")
    allowed = ("-c", "protocol.file.allow=always")
    _git(outer, *allowed, "submodule", "--quiet", "add", str(source), "library")
    return outer / "library"


@pytest.mark.parametrize("make", [_a_subfolder, _a_new_subfolder, _a_linked_worktree, _a_submodule])
def test_folders_that_belong_to_their_repository_still_work(
    outer: Path, monkeypatch: pytest.MonkeyPatch, make: Callable[[Path], Path]
) -> None:
    folder = make(outer)
    monkeypatch.setenv("GIT_DIR", str(outer / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(outer))
    (folder / "new.txt").write_text("new\n", encoding="utf-8")

    assert run_git(("add", "--", "new.txt"), cwd=folder, label="test").returncode == 0

    monkeypatch.delenv("GIT_DIR")
    monkeypatch.delenv("GIT_WORK_TREE")
    assert _git(folder, "diff", "--cached", "--name-only", "--relative", ".") == "new.txt\n"
    assert run_git(("reset", "--hard"), cwd=folder, label="test").returncode == 0
    assert not (folder / "new.txt").exists()
