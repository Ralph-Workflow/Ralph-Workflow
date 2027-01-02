from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from ralph.git._held_back_state import worktree_git_dir
from ralph.git.git_call_policy import GIT_CALL_FAILURES
from ralph.git.live_git_process import git_may_be_at_work, name_left_locks
from ralph.git.rebase._files_not_put_back_error import FilesNotPutBackError
from ralph.git.rebase.put_files_back import SCRATCH_PREFIX, KilledWrite, put_files_back
from ralph.git.subprocess_runner import run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import atomic_write_bytes_if_changed

if TYPE_CHECKING:
    from pathlib import Path

__all__ = [
    "UnappliedPick",
    "is_between_two_commits",
    "put_back_unapplied_pick",
    "unapplied_pick",
    "way_out_of_unapplied_pick",
]

_STOPS: Final = ("REBASE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "MERGE_HEAD")
_MERGED: Final = 0
_CONFLICTED: Final = 1


@dataclass(frozen=True, slots=True)
class UnappliedPick:
    folder: Path
    line: str
    commit: str
    head: str
    after: str
    conflicted: frozenset[str]
    started_at: str
    onto: str

    @property
    def name(self) -> str:
        shown = self.line.encode("utf-8", errors="surrogateescape").decode(
            "utf-8", errors="replace"
        )
        return " ".join((self.commit[:12], *shown.split(" ")[2:]))


def unapplied_pick(root: Path) -> UnappliedPick | None:
    git_dir = worktree_git_dir(root)
    folder = None if git_dir is None else git_dir / "rebase-merge"
    if git_dir is None or folder is None:
        return None
    if (folder / "stopped-sha").exists() and (git_dir / "REBASE_HEAD").exists():
        return None
    line = next(reversed(_read(folder / "done").splitlines()), "")
    command, _space, rest = line.partition(" ")
    commit = rest.partition(" ")[0]
    applied = f"{_read(folder / 'rewritten-list')}\n{_read(folder / 'rewritten-pending')}"
    if command != "pick" or any(row.startswith(commit) for row in applied.splitlines()):
        return None
    head, tree = _git(root, "rev-parse", "HEAD^{commit}", "HEAD^{tree}").split()
    merged = run_git(
        (
            "merge-tree",
            "--write-tree",
            "--no-messages",
            "--name-only",
            "-z",
            f"--merge-base={commit}^",
            head,
            commit,
        ),
        cwd=root,
        label="unapplied-pick:merge-tree",
    )
    if merged.returncode not in (_MERGED, _CONFLICTED):
        raise RuntimeError(f"git could not apply {commit}: {merged.stderr.strip()}")
    after, *conflicted = merged.stdout.strip("\0").split("\0")
    if after == tree:
        return None
    return UnappliedPick(
        folder=folder,
        line=line,
        commit=commit,
        head=head,
        after=after,
        conflicted=frozenset(conflicted),
        started_at=_read(folder / "orig-head").strip(),
        onto=_read(folder / "onto").strip(),
    )


def is_between_two_commits(root: Path) -> bool:
    git_dir = worktree_git_dir(root)
    folder = None if git_dir is None else git_dir / "rebase-merge"
    if git_dir is None or folder is None or not (folder / "git-rebase-todo").exists():
        return False
    stopped = (folder / "stopped-sha", *(git_dir / name for name in _STOPS))
    return (
        not any(mark.exists() for mark in stopped)
        and (folder / "onto").exists()
        and not _read(git_dir / "HEAD").startswith("ref: ")
        and not _git(root, "status", "--porcelain", "--untracked-files=no")
    )


def put_back_unapplied_pick(root: Path, pick: UnappliedPick) -> str:
    try:
        if git_may_be_at_work(root, pick.folder.parent):
            raise FilesNotPutBackError("a git process is at work here")
        put_files_back(
            root,
            KilledWrite(
                folder=pick.folder,
                before=pick.head,
                after=pick.after,
                parents=(pick.head, pick.commit),
                kept_as="half-applied",
                happened=f"git was stopped while it applied {pick.name}",
                conflicted=pick.conflicted,
            ),
        )
        _put_line_back(pick)
    except GIT_CALL_FAILURES as exc:
        kept = exc.kept if isinstance(exc, FilesNotPutBackError) else ""
        return f"{way_out_of_unapplied_pick(pick, kept=kept)}. Ralph stopped because: {exc}"
    return ""


def _put_line_back(pick: UnappliedPick) -> None:
    todo, done = pick.folder / "git-rebase-todo", pick.folder / "done"
    left = _read(todo)
    if not left.startswith(f"{pick.line}\n"):
        _write(todo, f"{pick.line}\n{left}")
    _write(done, "".join(_read(done).splitlines(keepends=True)[:-1]))
    (pick.folder / "stopped-sha").unlink(missing_ok=True)


def way_out_of_unapplied_pick(pick: UnappliedPick, *, kept: str = "") -> str:
    done = (
        f"Ralph began to put the files back and could not finish; all versions it found are kept "
        f"in {kept}."
        if kept
        else "Nothing was changed."
    )
    return (
        f"git was stopped while it applied {pick.name}, and `git rebase --continue` would leave "
        f"that commit out. {done} {name_left_locks(pick.folder.parent)}`git rebase --abort` puts "
        "the branch and its files back as they were before the rebase; it also removes later "
        "uncommitted changes of files that git tracks"
    )


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="surrogateescape")
    except FileNotFoundError:
        return ""


def _write(path: Path, text: str) -> None:
    atomic_write_bytes_if_changed(
        DEFAULT_FILE_BACKEND,
        path,
        text.encode("utf-8", errors="surrogateescape"),
        tmp_path=path.with_name(f"{SCRATCH_PREFIX}{path.name}"),
        sync_directory=True,
    )


def _git(root: Path, *args: str) -> str:
    answer = run_git(args, cwd=root, label=f"unapplied-pick:{args[0]}")
    if answer.returncode != 0:
        raise RuntimeError(f"`git {args[0]}` failed: {answer.stderr.strip()}")
    return answer.stdout
