from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from ralph.git._held_back_state import worktree_git_dir
from ralph.git.git_call_policy import GIT_CALL_FAILURES
from ralph.git.live_git_process import git_may_be_at_work, name_left_locks
from ralph.git.rebase.commits_left_out import CommitsOfARebase, commits_left_out
from ralph.git.rebase.half_started_rebase import end_half_started_rebase
from ralph.git.subprocess_runner import run_git

if TYPE_CHECKING:
    from pathlib import Path

__all__ = [
    "FinishedRebase",
    "end_finished_rebase",
    "finished_rebase",
    "way_out_of_finished_rebase",
]

_BRANCHES: Final = "refs/heads/"
_ON_A_BRANCH: Final = f"ref: {_BRANCHES}"
_MOVES_READ: Final = 2


@dataclass(frozen=True, slots=True)
class FinishedRebase:
    folder: Path
    branch: str
    on_branch: bool
    started_at: str
    onto: str
    tip: str


def finished_rebase(root: Path, *, started_at: str = "") -> FinishedRebase | None:
    git_dir = worktree_git_dir(root)
    folder = None if git_dir is None else git_dir / "rebase-merge"
    if git_dir is None or folder is None or not folder.is_dir():
        return None
    head = _read(git_dir / "HEAD").strip()
    if head.startswith(_ON_A_BRANCH):
        began = started_at or _read(folder / "orig-head").strip()
        return _being_cleaned_up(root, folder, head.removeprefix(_ON_A_BRANCH), began)
    return _not_back_on_its_branch(root, folder)


def _being_cleaned_up(
    root: Path, folder: Path, branch: str, started_at: str
) -> FinishedRebase | None:
    wanted = ("log", "-g", f"-{_MOVES_READ}", "--format=%H %gs", f"{_BRANCHES}{branch}", "--")
    moves = run_git(wanted, cwd=root, label="finished-rebase:moves").stdout.splitlines()
    if len(moves) < _MOVES_READ:
        return None
    tip, _space, happened = moves[0].partition(" ")
    finish = f"rebase (finish): {_BRANCHES}{branch} onto "
    if (
        not happened.startswith(finish)
        or moves[1].partition(" ")[0] != started_at
        or _git(root, "rev-parse", "HEAD^{commit}").strip() != tip
    ):
        return None
    return FinishedRebase(
        folder=folder,
        branch=branch,
        on_branch=True,
        started_at=started_at,
        onto=happened.removeprefix(finish),
        tip=tip,
    )


def _not_back_on_its_branch(root: Path, folder: Path) -> FinishedRebase | None:
    if not (folder / "done").exists():
        return None
    left = [row for row in _read(folder / "git-rebase-todo").splitlines() if row.strip()]
    branch = _read(folder / "head-name").strip()
    if (
        any(not row.startswith("#") for row in left)
        or (folder / "stopped-sha").exists()
        or not branch.startswith(_BRANCHES)
    ):
        return None
    head, tip = _git(root, "rev-parse", "HEAD^{commit}", f"{branch}^{{commit}}").split()
    started_at = _read(folder / "orig-head").strip()
    if head != tip or tip == started_at:
        return None
    return FinishedRebase(
        folder=folder,
        branch=branch.removeprefix(_BRANCHES),
        on_branch=False,
        started_at=started_at,
        onto=_read(folder / "onto").strip(),
        tip=tip,
    )


def end_finished_rebase(
    root: Path, rebase: FinishedRebase, *, resolved_to_nothing: tuple[str, ...] = ()
) -> str:
    try:
        if git_may_be_at_work(root, rebase.folder.parent):
            raise RuntimeError("a git process is at work here")
        missing = commits_left_out(
            root,
            CommitsOfARebase(
                before=rebase.started_at,
                after=rebase.tip,
                onto=rebase.onto,
                resolved_to_nothing=resolved_to_nothing,
            ),
        )
        if missing:
            raise RuntimeError(f"these commits did not come along: {', '.join(missing)}")
        if not rebase.on_branch:
            _git(root, "symbolic-ref", "HEAD", f"{_BRANCHES}{rebase.branch}")
        end_half_started_rebase(root)
    except GIT_CALL_FAILURES as exc:
        return f"{way_out_of_finished_rebase(rebase)}. Ralph does not do it, because {exc}"
    return ""


def way_out_of_finished_rebase(rebase: FinishedRebase) -> str:
    back = "" if rebase.on_branch else f", and `git switch {rebase.branch}` goes back to the branch"
    return (
        f"git has finished the rebase of {rebase.branch}, but was stopped before it cleaned up. "
        f"The branch as it was before is {rebase.started_at}. "
        f"{name_left_locks(rebase.folder.parent)}`git rebase --quit` ends the rebase{back}"
    )


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="surrogateescape")
    except FileNotFoundError:
        return ""


def _git(root: Path, *args: str) -> str:
    answer = run_git(args, cwd=root, label=f"finished-rebase:{args[0]}")
    if answer.returncode != 0:
        raise RuntimeError(f"`git {args[0]}` failed: {answer.stderr.strip()[:200]}")
    return answer.stdout
