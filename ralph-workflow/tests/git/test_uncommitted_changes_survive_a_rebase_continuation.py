from __future__ import annotations

import shlex
import subprocess
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.git import worktree_snapshot
from ralph.git.rebase import set_aside
from ralph.git.rebase.rebase_continuation import (
    RebaseContinuationError,
    continue_rebase_at,
    rebase_in_progress_at,
)
from ralph.git.rebase.set_aside import set_aside_note
from ralph.git.subprocess_runner import GitRunResult, run_git
from ralph.pipeline.conflict_resolution.rebase_loop import finish_resolved_rebase_stops
from tests._non_ascii_filename import write_non_ascii_file

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.subprocess_e2e

_STEP = "git-rebase:set-aside-"

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "paused": ("Exercise non-ASCII paths even on filesystems that reject invalid UTF-8 bytes."),
    "test_a_failed_step_leaves_every_change_where_it_was": (
        "the changes are now saved by ralph.git.worktree_snapshot, which every snapshot of the "
        "worktree shares, so the stand-in for a failing git also covers that module; the "
        "expectations are unchanged"
    ),
}


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ("git", *args), cwd=root, check=True, capture_output=True, text=True, errors="replace"
    ).stdout


def _commit(root: Path, conflicting: str) -> None:
    (root / "conflict.txt").write_text(conflicting)
    _git(root, "add", "--all")
    _git(root, "commit", "--quiet", "-m", conflicting)


@pytest.fixture
def paused(tmp_git_repo: Path) -> Path:
    root = tmp_git_repo
    (root / "long.txt").write_text("".join(f"line {number}\n" for number in range(9)))
    (root / "picture.bin").write_bytes(b"\0\1\2")
    (root / "removed.txt").write_text("removed\n")
    (root / "tool.sh").write_text("run\n")
    odd = write_non_ascii_file(root, b"gr\xf6sse.txt", "small\n")
    _commit(root, "base\n")
    _git(root, "branch", "target")
    _commit(root, "feature\n")
    feature = _git(root, "rev-parse", "HEAD").strip()
    _git(root, "checkout", "--quiet", "target")
    _commit(root, "target\n")
    _git(root, "checkout", "--quiet", "-B", "feature", feature)
    subprocess.run(("git", "rebase", "target"), cwd=root, check=False, capture_output=True)
    (root / "conflict.txt").write_text("resolved\n")
    _git(root, "add", "conflict.txt")
    (root / "conflict.txt").write_text("resolved\nand edited again\n")
    (root / "long.txt").write_text("".join(f"line {number}\n" for number in range(8)) + "last\n")
    (root / "picture.bin").write_bytes(b"\0\3")
    (root / "removed.txt").unlink()
    (root / "tool.sh").chmod(0o755)
    odd.write_text("large\n")
    return root


def _changes(root: Path) -> str:
    return _git(root, "diff", "--binary", "--no-ext-diff", "--no-color")


def _patches(root: Path) -> list[Path]:
    return list((root / ".git").glob("ralph-set-aside-*"))


def _fail(monkeypatch: pytest.MonkeyPatch, *steps: str, after: tuple[str, ...] = ()) -> None:
    def failing(args: tuple[str, ...], *, cwd: Path, label: str) -> GitRunResult:
        if label.removeprefix(_STEP) not in steps:
            return run_git(args, cwd=cwd, label=label)
        if label == f"{_STEP}checkout" and after:
            _git(cwd, *after)
        return GitRunResult(args=("git", *args), returncode=124, stdout="", stderr="timed out")

    monkeypatch.setattr(set_aside, "run_git", failing)
    monkeypatch.setattr(worktree_snapshot, "run_git", failing)


_SETTINGS = {
    "apply.ignoreWhitespace": "change",
    "color.ui": "always",
    "core.autocrlf": "true",
    "diff.context": "0",
    "diff.external": "false",
    "diff.noprefix": "true",
    "diff.renames": "copies",
}


@pytest.mark.parametrize("settings", [{}, _SETTINGS])
def test_every_kind_of_change_is_back_after_the_rebase(
    paused: Path, settings: dict[str, str]
) -> None:
    for name, value in settings.items():
        _git(paused, "config", name, value)
    before = _changes(paused)

    continue_rebase_at(paused)

    assert not rebase_in_progress_at(paused)
    assert _changes(paused) == before
    assert _patches(paused) == []
    assert set_aside_note(paused) == ""


@pytest.mark.parametrize(
    "step", ["status", "save", "compare", "write", "check", "list", "checkout"]
)
def test_a_failed_step_leaves_every_change_where_it_was(
    paused: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    before = _changes(paused)
    _fail(monkeypatch, step)

    with pytest.raises(RebaseContinuationError, match="timed out"):
        continue_rebase_at(paused)

    assert _changes(paused) == before
    assert _patches(paused) == []


def test_a_checkout_that_stops_halfway_is_undone_and_the_integration_goes_on(
    paused: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _changes(paused)
    _fail(monkeypatch, "checkout", after=("checkout", "--", "removed.txt", "picture.bin"))

    assert finish_resolved_rebase_stops(paused, "target") is False

    assert _changes(paused) == before
    assert _patches(paused) == []


def test_changes_that_cannot_be_put_back_are_named_with_the_command_that_does_it(
    paused: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _changes(paused)
    _fail(monkeypatch, "checkout", "undo", after=("checkout", "--", "."))

    with pytest.raises(RebaseContinuationError) as raised:
        continue_rebase_at(paused)

    assert _changes(paused) == ""
    (patch,) = _patches(paused)
    assert str(patch.resolve()) in set_aside_note(paused)
    command = str(raised.value).rpartition("run there: ")[2]
    subprocess.run(shlex.split(command), cwd=paused, check=True)
    assert _changes(paused) == before


def test_a_finished_rebase_stays_finished_when_the_changes_do_not_fit_any_more(
    paused: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fail(monkeypatch, "restore")
    shown: list[str] = []
    sink = logger.add(lambda message: shown.append(str(message)), level="WARNING")
    try:
        continue_rebase_at(paused)
        (patch,) = _patches(paused)
        named_when_kept = sum(str(patch.resolve()) in line for line in shown)
        shown.clear()
        note = set_aside_note(paused)
    finally:
        logger.remove(sink)

    assert not rebase_in_progress_at(paused)
    assert named_when_kept
    assert str(patch.resolve()) in note
    assert any(str(patch.resolve()) in line for line in shown)


def test_a_file_only_announced_to_git_is_not_emptied(paused: Path) -> None:
    (paused / "new.txt").write_text("new\n")
    _git(paused, "add", "--intent-to-add", "new.txt")
    before = _changes(paused)

    with pytest.raises(RebaseContinuationError, match=r"git add -N.*new\.txt"):
        continue_rebase_at(paused)

    assert _changes(paused) == before
    assert _patches(paused) == []


def test_untracked_files_in_the_place_of_a_removed_file_are_not_deleted(paused: Path) -> None:
    (paused / "removed.txt").mkdir()
    untracked = paused / "removed.txt" / "untracked.txt"
    untracked.write_text("only here\n")

    with pytest.raises(RebaseContinuationError, match=r"does not track.*removed\.txt"):
        continue_rebase_at(paused)

    assert untracked.read_text() == "only here\n"


def test_an_edit_git_was_told_not_to_look_at_stays(paused: Path) -> None:
    _git(paused, "restore", "tool.sh")
    _git(paused, "update-index", "--assume-unchanged", "tool.sh")
    (paused / "tool.sh").write_text("local edit\n")

    continue_rebase_at(paused)

    assert not rebase_in_progress_at(paused)
    assert (paused / "tool.sh").read_text() == "local edit\n"


def test_an_edit_made_after_saving_stays_and_the_rebase_waits(
    paused: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _git(paused, "restore", "tool.sh")

    def edited_meanwhile(args: tuple[str, ...], *, cwd: Path, label: str) -> GitRunResult:
        if label == f"{_STEP}checkout":
            (cwd / "tool.sh").write_text("edited meanwhile\n")
        return run_git(args, cwd=cwd, label=label)

    monkeypatch.setattr(set_aside, "run_git", edited_meanwhile)
    long_text = (paused / "long.txt").read_text()

    with pytest.raises(RebaseContinuationError):
        continue_rebase_at(paused)

    assert rebase_in_progress_at(paused)
    assert (paused / "tool.sh").read_text() == "edited meanwhile\n"
    assert (paused / "long.txt").read_text() == long_text
    assert _patches(paused) == []
