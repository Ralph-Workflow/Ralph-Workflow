from __future__ import annotations

import os
import re
import shlex
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git._dirty_paths import list_dirty_paths
from ralph.git.merge import stage_paths, unmerged_paths
from ralph.git.subprocess_runner import GitRunOptions, run_git
from ralph.process.owner_stamp import own_identity

if TYPE_CHECKING:
    from ralph.git.git_run_result import GitRunResult

__all__ = [
    "RestoreConflictResolver",
    "development_work_set_aside",
    "warn_of_work_left_in_a_stash",
]

_MESSAGE: Final = "ralph: development work set aside while a policy round lands"
_LINK_MODE: Final = "120000"
_LIST_CHANGES: Final = ("diff", "--name-only", "--no-renames", "--no-relative", "-z")
_SHOWN_PATHS: Final = 5
_ERRORS: Final = (OSError, RuntimeError, ValueError)

RestoreConflictResolver = Callable[[Path], bool]


def _git(root: Path, step: str, *args: str) -> GitRunResult:
    return run_git(args, cwd=root, label=f"policy-round:{step}")


def _output(root: Path, step: str, *args: str) -> str:
    result = _git(root, step, *args)
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout).strip()[:200])
    return result.stdout


def _names(listing: str) -> frozenset[str]:
    return frozenset(name for name in listing.split("\0") if name)


def _place(root: Path) -> str:
    return f"in {root.resolve()}"


def _ralph_stashes(root: Path) -> dict[str, str]:
    listed = _output(root, "list", "stash", "list", "--format=%H %gs").splitlines()
    entries = (line.partition(" ") for line in listed)
    return {sha: subject for sha, _, subject in entries if f": {_MESSAGE}" in subject}


def _own_stashes(root: Path) -> list[str]:
    return [sha for sha, subject in _ralph_stashes(root).items() if subject.endswith(_place(root))]


def _how_to_get_it(root: Path, sha: str) -> str:
    folder = str(root.resolve().with_name(f"{root.resolve().name}-set-aside-{sha[:9]}"))
    create = shlex.join(("git", "-C", str(root), "worktree", "add", "--detach", folder, f"{sha}^1"))
    fill = shlex.join(("git", "-C", folder, "stash", "apply", "--index", sha))
    return (
        f"To get all of it in a new folder, without changing anything here, run: {create} && {fill}"
    )


def _drop(root: Path, sha: str) -> None:
    listed = _output(root, "list", "stash", "list", "--format=%H").split()
    if sha not in listed:
        return
    dropped = _output(root, "drop-restored", "stash", "drop", f"stash@{{{listed.index(sha)}}}")
    named = re.search(r"\(([0-9a-f]{40,64})\)", dropped)
    other = sha if named is None else str(named.group(1))
    if other == sha:
        return
    subject = _output(root, "read-dropped", "log", "-1", "--format=%s", other).strip()
    _output(root, "return-dropped", "stash", "store", "-m", subject, other)
    logger.warning("another worktree used the stash at the same moment; {} is kept", sha)


def _resolve_conflicted_restore(root: Path, resolver: RestoreConflictResolver | None) -> bool:
    paths = tuple(path for path in unmerged_paths(root) if path != "<unmerged-path-query-failed>")
    if not paths:
        return False
    if resolver is None or not resolver(root) or not stage_paths(root, paths):
        return False
    if unmerged_paths(root):
        return False
    logger.info(
        "resolved {} path(s) where the restored development work conflicted with the round",
        len(paths),
    )
    return True


def _tracked_not_back(root: Path, sha: str) -> frozenset[str]:
    merge = ("merge-tree", "--write-tree", "--no-messages", "--name-only", "-z")
    merged = _git(root, "merge-check", *merge, f"--merge-base={sha}^1", "HEAD", sha)
    if merged.returncode > 1:
        return frozenset()
    tree, _, conflicted = merged.stdout.partition("\0")
    saved = _names(_output(root, "saved-changes", *_LIST_CHANGES, "HEAD", tree, "--"))
    differs = _names(_output(root, "compare", *_LIST_CHANGES, tree, "--"))
    return (saved & differs) - _names(conflicted)


def _only_staged_not_back(root: Path, sha: str) -> frozenset[str]:
    staged = _names(_output(root, "saved-index", *_LIST_CHANGES, f"{sha}^1", f"{sha}^2", "--"))
    only_staged = staged & _names(
        _output(root, "saved-index", *_LIST_CHANGES, f"{sha}^2", sha, "--")
    )
    if not only_staged:
        return only_staged
    listed = _output(root, "compare-index", *_LIST_CHANGES, "--cached", f"{sha}^2", "--")
    return only_staged & _names(listed)


def _blob_on_disk(root: Path, path: str, mode: str) -> str:
    place = root / path
    if place.is_symlink() != (mode == _LINK_MODE):
        return ""
    if not place.is_symlink():
        return _git(root, "hash-restored", "hash-object", "--", path).stdout.strip()
    options = GitRunOptions(input_data=os.fsencode(place.readlink()))
    label = "policy-round:hash-restored-link"
    return run_git(
        ("hash-object", "--stdin"), cwd=root, label=label, options=options
    ).stdout.strip()


def _untracked_not_back(root: Path, sha: str) -> frozenset[str]:
    parents = _output(root, "saved-parents", "rev-list", "--parents", "--max-count=1", sha).split()
    if len(parents) <= len(("commit", "base", "index")):
        return frozenset()
    missing: set[str] = set()
    for row in _output(root, "saved-untracked", "ls-tree", "-r", "-z", parents[-1]).split("\0"):
        details, separator, path = row.partition("\t")
        if not separator:
            continue
        mode, _kind, blob = details.split()
        if _blob_on_disk(root, path, mode) != blob:
            missing.add(path)
    return frozenset(missing)


def _not_back(root: Path, sha: str) -> list[str]:
    return sorted(
        _tracked_not_back(root, sha)
        | _only_staged_not_back(root, sha)
        | _untracked_not_back(root, sha)
    )


def _put_back(root: Path, sha: str, resolver: RestoreConflictResolver | None) -> str:
    applied = _git(root, "restore", "stash", "apply", "--index", sha)
    if applied.returncode != 0:
        applied = _git(root, "restore", "stash", "apply", sha)
    if applied.returncode != 0 and not _resolve_conflicted_restore(root, resolver):
        return (applied.stderr or applied.stdout).strip()[:200] or "git gave no reason"
    missing = _not_back(root, sha)
    if missing:
        more = f" and {len(missing) - _SHOWN_PATHS} more" if len(missing) > _SHOWN_PATHS else ""
        shown = ", ".join(missing[:_SHOWN_PATHS])
        return f"these files are not back as they were saved: {shown}{more}"
    _drop(root, sha)
    return ""


def _restored(root: Path, sha: str, resolver: RestoreConflictResolver | None) -> bool:
    try:
        reason = _put_back(root, sha, resolver)
    except _ERRORS as exc:
        reason = str(exc)
    if reason:
        logger.error(
            "development work could not be put back completely in {} ({}). All of it stays in the "
            "stash {}. {}",
            root,
            reason,
            sha,
            _how_to_get_it(root, sha),
        )
    return not reason


@contextmanager
def development_work_set_aside(
    root: Path, resolver: RestoreConflictResolver | None = None
) -> Iterator[None]:
    if not list_dirty_paths(root):
        yield
        return
    earlier = _own_stashes(root)
    message = f"{_MESSAGE} ({own_identity()}) {_place(root)}"
    pushed = _git(root, "set-aside", "stash", "push", "--include-untracked", "--message", message)
    try:
        saved = next((sha for sha in _own_stashes(root) if sha not in earlier), None)
    except _ERRORS as exc:
        raise RuntimeError(
            f"the stash list could not be read ({exc}); if files are missing, they are in the "
            f"stash '{message}'"
        ) from exc
    if pushed.returncode != 0:
        detail = (pushed.stderr or pushed.stdout).strip()[:200]
        if saved is None:
            raise RuntimeError(f"could not set development work aside, nothing moved: {detail}")
        whereabouts = (
            "it is back in the working tree"
            if _restored(root, saved, resolver)
            else f"it is in the stash {saved}"
        )
        raise RuntimeError(f"could not set development work aside, {whereabouts}: {detail}")
    try:
        yield
    finally:
        if saved is not None:
            _restored(root, saved, resolver)


def warn_of_work_left_in_a_stash(root: Path) -> None:
    try:
        stashes = _ralph_stashes(root)
    except _ERRORS as exc:
        logger.debug("the stash list could not be read: {}", exc)
        return
    for sha, subject in stashes.items():
        if subject.endswith(_place(root)):
            whose = f"of {root}"
        elif subject.endswith(_MESSAGE):
            whose = "of a worktree of this repository"
        else:
            continue
        logger.warning(
            "uncommitted development work {} is still in the stash {} ('{}'), probably because a "
            "run was stopped while a policy round landed. {}",
            whose,
            sha,
            subject,
            _how_to_get_it(root, sha),
        )
