from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from ralph.git._held_back_state import worktree_git_dir
from ralph.git.live_git_process import name_left_locks
from ralph.git.subprocess_runner import run_git

if TYPE_CHECKING:
    from pathlib import Path

__all__ = [
    "SCRATCH_PREFIX",
    "HalfStartedRebase",
    "end_half_started_rebase",
    "half_started_rebase",
    "way_out_of_half_started_rebase",
]

SCRATCH_PREFIX: Final = "ralph-half-rebase-"
_ON_A_BRANCH: Final = "ref: refs/heads/"
_FIRST_FILES: Final = {
    "rebase-merge": frozenset(
        {
            "autostash",
            "drop_redundant_commits",
            "git-rebase-todo",
            "git-rebase-todo.backup",
            "git-rebase-todo.backup.lock",
            "git-rebase-todo.lock",
            "head-name",
            "interactive",
            "keep_redundant_commits",
            "no-reschedule-failed-exec",
            "onto",
            "orig-head",
            "quiet",
            "reschedule-failed-exec",
            "signoff",
            "strategy",
            "strategy-opts",
            "verbose",
        }
    ),
    "rebase-apply": frozenset({"autostash"}),
}


@dataclass(frozen=True, slots=True)
class HalfStartedRebase:
    folder: Path
    branch: str
    started_at: str
    onto: str
    recorded_branch: str
    recorded_start: str
    autostash: str
    files_may_have_changed: bool


def half_started_rebase(root: Path) -> HalfStartedRebase | None:
    git_dir = worktree_git_dir(root)
    if git_dir is None:
        return None
    folder = next((git_dir / name for name in _FIRST_FILES if (git_dir / name).is_dir()), None)
    if folder is None:
        return None
    names = {entry.name for entry in folder.iterdir() if not entry.name.startswith(SCRATCH_PREFIX)}
    head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
    if not names <= _FIRST_FILES[folder.name] or not head.startswith(_ON_A_BRANCH):
        return None
    tip = run_git(("rev-parse", "--verify", "HEAD^{commit}"), cwd=root, label="half-rebase:tip")
    if tip.returncode != 0:
        raise RuntimeError(f"git could not read the commit of HEAD: {tip.stderr.strip()}")
    autostash = _read(folder / "autostash")
    return HalfStartedRebase(
        folder=folder,
        branch=head.removeprefix(_ON_A_BRANCH),
        started_at=tip.stdout.strip(),
        onto=_read(folder / "onto"),
        recorded_branch=_read(folder / "head-name").removeprefix("refs/heads/"),
        recorded_start=_read(folder / "orig-head"),
        autostash=autostash,
        files_may_have_changed="git-rebase-todo" in names or "autostash" in names,
    )


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""


def end_half_started_rebase(root: Path) -> None:
    ended = run_git(("rebase", "--quit"), cwd=root, label="half-rebase:quit")
    if ended.returncode != 0:
        raise RuntimeError(f"`git rebase --quit` failed: {ended.stderr.strip()}")


def way_out_of_half_started_rebase(
    half: HalfStartedRebase, *, done: str = "Nothing was changed."
) -> str:
    told = (
        f"git was stopped while it began a rebase of {half.branch}. The branch still has all its "
        "commits, but files in the worktree may be missing or already be those of the other "
        f"branch. {done} {name_left_locks(half.folder.parent)}"
    )
    if half.recorded_start:
        return (
            f"{told}`git rebase --abort` puts the files back; it also removes later uncommitted "
            "changes of files that git tracks"
        )
    return (
        f"{told}`git rebase --quit` ends the rebase and leaves the files as they are; changes that "
        "git had set aside are then the newest entry of its stash"
    )
