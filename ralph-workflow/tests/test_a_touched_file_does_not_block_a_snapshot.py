from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

from ralph.git import worktree_snapshot
from ralph.git.rebase.set_aside import unstaged_changes
from ralph.git.subprocess_runner import GitRunResult, run_git
from ralph.git.worktree_snapshot import WorktreeSnapshotError, snapshot_of_changes
from ralph.pipeline.auto_integrate_backup_refs import create_stale_resolution_snapshot
from ralph.pipeline.catchup_local_copies import LocalCopies, find_local_copies
from ralph.pipeline.integration_cleanup import (
    RunGitCleanupPort,
    capture_planning_baseline,
    run_residue_cleanup,
)
from ralph.pipeline.integration_decision import NextAction

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.pipeline.integration_cleanup import PlanningResidue

pytestmark = pytest.mark.subprocess_e2e

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_touched_file_is_no_local_edit_whatever_the_git_settings_say": (
        "catch-up now looks for local edits in find_local_copies; no edit, no staged file and no "
        "file to be replaced is what the empty list of overlapping edits meant before"
    ),
}


def _git(root: Path, *args: str) -> str:
    result = run_git(args, cwd=root, label="touched-file-test")
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@pytest.fixture
def root(tmp_git_repo: Path) -> Path:
    (tmp_git_repo / "app.py").write_text("x = 1\n")
    _git(tmp_git_repo, "add", "app.py")
    _git(tmp_git_repo, "commit", "-m", "app")
    os.utime(tmp_git_repo / "app.py", (2_000_000_000, 2_000_000_000))
    return tmp_git_repo


def test_a_touched_file_is_no_change_and_no_error(root: Path) -> None:
    head = _git(root, "rev-parse", "HEAD")

    _ref, feature = create_stale_resolution_snapshot(root, "main", head)

    assert feature == head


def test_a_real_change_beside_a_touched_file_is_saved(root: Path) -> None:
    (root / "other.py").write_text("y = 1\n")
    _git(root, "add", "other.py")

    saved = snapshot_of_changes(root, "work", label="touched-file-test")

    assert _git(root, "show", f"{saved}:other.py") == "y = 1"


def test_a_touched_file_is_no_local_edit_whatever_the_git_settings_say(root: Path) -> None:
    _git(root, "config", "diff.autoRefreshIndex", "false")
    before = _git(root, "rev-parse", "HEAD~1")

    assert find_local_copies(root, before, "HEAD") == LocalCopies()
    assert unstaged_changes(root) == {}


@pytest.mark.parametrize(
    ("said", "reason"),
    [("", "git gave no reason"), ("disk quota exceeded\n", "disk quota exceeded")],
)
def test_nothing_is_reset_when_the_changes_cannot_be_saved(
    root: Path, monkeypatch: pytest.MonkeyPatch, said: str, reason: str
) -> None:
    class Ledger:
        def charge_residue_attempt(self, root: Path, *, residue: PlanningResidue) -> NextAction:
            return NextAction.SAVE_AND_RESTORE

    git = RunGitCleanupPort()
    baseline = capture_planning_baseline(root, git=git)
    assert baseline is not None
    (root / "app.py").write_text("x = 2\n")

    def full(args: tuple[str, ...], *, cwd: Path, label: str) -> GitRunResult:
        return GitRunResult(args=("git", *args), returncode=1, stdout="", stderr=said)

    monkeypatch.setattr(worktree_snapshot, "run_git", full)

    with pytest.raises(WorktreeSnapshotError, match=f"exit code 1: {reason}"):
        snapshot_of_changes(root, "work", label="touched-file-test")
    outcome = run_residue_cleanup(root, baseline=baseline, git=git, ledger=Ledger())

    assert outcome.refused
    assert (root / "app.py").read_text() == "x = 2\n"
