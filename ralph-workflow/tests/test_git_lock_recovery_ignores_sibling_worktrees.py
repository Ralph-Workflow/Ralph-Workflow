from __future__ import annotations

from typing import TYPE_CHECKING

from ralph.git import lock_recovery as lr

if TYPE_CHECKING:
    from pathlib import Path


def _repo_with_two_linked_worktrees(root: Path) -> tuple[Path, Path, Path]:
    common = root / ".git"
    (common / "refs" / "heads").mkdir(parents=True)
    (common / "objects").mkdir()
    (common / "HEAD").write_text("ref: refs/heads/main\n")
    own = common / "worktrees" / "wt-b"
    sibling = common / "worktrees" / "wt-c"
    for git_dir in (own, sibling):
        git_dir.mkdir(parents=True)
        (git_dir / "HEAD").write_text("ref: refs/heads/feature\n")
        (git_dir / "commondir").write_text("../..\n")
    return common, own, sibling


def test_a_command_in_one_worktree_never_waits_on_a_siblings_live_index_lock(
    tmp_path: Path,
) -> None:
    common, own, sibling = _repo_with_two_linked_worktrees(tmp_path)
    sibling_lock = sibling / "index.lock"
    sibling_lock.write_text("")
    sleeps: list[float] = []

    recovered = lr.retry_after_lock_failure(
        own,
        common,
        "error: could not lock a ref: File exists",
        cwd=tmp_path,
        operation="run_git:git-worktree-list",
        sleep=sleeps.append,
    )

    assert recovered is True
    assert sleeps == []
    assert sibling_lock.exists()


def test_repair_still_sees_every_worktrees_locks(tmp_path: Path) -> None:
    common, _own, sibling = _repo_with_two_linked_worktrees(tmp_path)
    sibling_lock = sibling / "index.lock"
    sibling_lock.write_text("")

    assert sibling_lock in lr.git_lock_candidates(common)
