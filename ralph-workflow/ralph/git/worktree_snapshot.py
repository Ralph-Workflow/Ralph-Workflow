from __future__ import annotations

from typing import TYPE_CHECKING, Final

from ralph.git.subprocess_runner import run_git

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["WorktreeSnapshotError", "snapshot_of_changes"]

_SHOWN_REASON: Final = 200


class WorktreeSnapshotError(RuntimeError):
    pass


def _forget_new_timestamps_of_unchanged_files(root: Path) -> None:
    run_git(("update-index", "-q", "--refresh"), cwd=root, label="worktree-snapshot:refresh")


def snapshot_of_changes(root: Path, message: str, *, label: str) -> str:
    _forget_new_timestamps_of_unchanged_files(root)
    saved = run_git(("stash", "create", message), cwd=root, label=label)
    if saved.returncode != 0:
        reason = (saved.stderr.strip() or saved.stdout.strip())[:_SHOWN_REASON]
        raise WorktreeSnapshotError(
            f"git could not save the uncommitted changes, exit code {saved.returncode}: "
            f"{reason or 'git gave no reason'}"
        )
    return saved.stdout.strip()
