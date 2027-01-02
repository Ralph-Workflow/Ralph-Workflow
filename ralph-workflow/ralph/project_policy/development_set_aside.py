from __future__ import annotations

import os
import re
import shlex
import stat
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git._dirty_paths import list_dirty_paths
from ralph.git.merge import conflict_stage_entries, stage_paths, unmerged_paths
from ralph.git.subprocess_runner import GitRunOptions, run_git
from ralph.process.owner_stamp import own_identity
from ralph.project_policy.landing_lock import begin_landing
from ralph.project_policy.restored_work import (
    name_kept_versions,
    remember_open_work,
    remember_resolved_work,
)
from ralph.project_policy.stash_drop import drop_stash

if TYPE_CHECKING:
    from ralph.git.git_run_result import GitRunResult
    from ralph.project_policy.landing_lock import Landing

__all__ = [
    "ERRORS",
    "RestoreConflictResolver",
    "content_is_back",
    "development_work_set_aside",
    "file_blobs",
    "finish_late_restore",
    "how_to_get_it",
    "how_to_remove_it",
    "keeps_modes",
    "link_blob",
    "merged_with_landed",
    "names",
    "only_staged_not_back",
    "output",
    "ralph_stashes",
    "stash_behind_conflict",
    "stash_with_message",
    "warn_of_work_left_in_a_stash",
]

_MESSAGE: Final = "ralph: development work set aside while a policy round lands"
_LINK_MODE: Final = "120000"
_EXECUTABLE_MODE: Final = "100755"
_LIST_CHANGES: Final = ("diff", "--name-only", "--no-renames", "--no-relative", "-z")
_PLAIN_NAME: Final = re.compile(r'[^"\r\n][^\r\n]*')
_SHOWN_PATHS: Final = 5
_THEIRS: Final = 3
ERRORS: Final = (OSError, RuntimeError, ValueError)

RestoreConflictResolver = Callable[[Path], bool]


def _git(root: Path, step: str, *args: str) -> GitRunResult:
    return run_git(args, cwd=root, label=f"policy-round:{step}")


def _with_lock(root: Path, step: str, lock: int, *args: str) -> GitRunResult:
    return run_git(
        ("-c", "core.fsmonitor=false", "stash", *args),
        cwd=root,
        label=f"policy-round:{step}",
        options=GitRunOptions(pass_fds=(lock,)),
    )


def output(root: Path, step: str, *args: str) -> str:
    result = _git(root, step, *args)
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout).strip()[:200])
    return result.stdout


def _reason(result: GitRunResult) -> str:
    return (result.stderr or result.stdout).strip()[:200]


def names(listing: str) -> frozenset[str]:
    return frozenset(name for name in listing.split("\0") if name)


def _place(root: Path) -> str:
    return f"in {root.resolve()}"


def ralph_stashes(root: Path) -> dict[str, str]:
    listed = output(root, "list", "stash", "list", "--format=%H %gs").splitlines()
    entries = (line.partition(" ") for line in listed)
    return {sha: subject for sha, _, subject in entries if f": {_MESSAGE}" in subject}


def stash_with_message(root: Path, message: str) -> str:
    stashes = ralph_stashes(root).items()
    return next((sha for sha, subject in stashes if subject.endswith(f": {message}")), "")


def _own_stashes(root: Path) -> list[str]:
    return [sha for sha, subject in ralph_stashes(root).items() if subject.endswith(_place(root))]


def how_to_get_it(root: Path, sha: str) -> str:
    folder = str(root.resolve().with_name(f"{root.resolve().name}-set-aside-{sha[:9]}"))
    create = shlex.join(("git", "-C", str(root), "worktree", "add", "--detach", folder, f"{sha}^1"))
    fill = shlex.join(("git", "-C", folder, "stash", "apply", "--index", sha))
    return (
        f"To get all of it in a new folder, without changing anything here, run: {create} && {fill}"
    )


def how_to_remove_it(root: Path, sha: str) -> str:
    where = shlex.join(("git", "-C", str(root), "stash"))
    return (
        f"Once you have everything, find the line with {sha} in "
        f"`{where} list --format='%gd %H %gs'` and run `{where} drop` with the name at its start"
    )


def _drop(root: Path, sha: str) -> None:
    if not drop_stash(root, sha):
        logger.warning(
            "all work is back in {}, but other worktrees kept using the stash, so {} is still in "
            "the list. {}",
            root,
            sha,
            how_to_remove_it(root, sha),
        )


def _unmerged(root: Path) -> tuple[str, ...]:
    return tuple(path for path in unmerged_paths(root) if path != "<unmerged-path-query-failed>")


def _resolve_conflicted_restore(
    root: Path, sha: str, resolver: RestoreConflictResolver | None
) -> bool:
    paths = _unmerged(root)
    if not paths:
        return False
    if resolver is None or not resolver(root) or not stage_paths(root, paths):
        return False
    if unmerged_paths(root):
        return False
    remember_resolved_work(root, sha, paths)
    logger.info(
        "resolved {} path(s) where the restored development work conflicted with the round",
        len(paths),
    )
    return True


def merged_with_landed(root: Path, sha: str) -> GitRunResult:
    merge = ("merge-tree", "--write-tree", "--no-messages", "--name-only", "-z")
    return _git(root, "merge-check", *merge, f"--merge-base={sha}^1", "HEAD", sha)


def _tracked_not_back(root: Path, sha: str, *, applied: bool) -> frozenset[str]:
    merged = merged_with_landed(root, sha)
    if merged.returncode > 1:
        if applied:
            return frozenset()
        raise RuntimeError(f"git could not confirm that all files are back: {_reason(merged)}")
    tree, _, conflicted = merged.stdout.partition("\0")
    saved = names(output(root, "saved-changes", *_LIST_CHANGES, "HEAD", tree, "--"))
    differs = names(output(root, "compare", *_LIST_CHANGES, tree, "--"))
    return (saved & differs) - names(conflicted)


def only_staged_not_back(root: Path, sha: str) -> frozenset[str]:
    staged = names(output(root, "saved-index", *_LIST_CHANGES, f"{sha}^1", f"{sha}^2", "--"))
    only_staged = staged & names(output(root, "saved-index", *_LIST_CHANGES, f"{sha}^2", sha, "--"))
    if not only_staged:
        return only_staged
    listed = output(root, "compare-index", *_LIST_CHANGES, "--cached", f"{sha}^2", "--")
    return only_staged & names(listed)


def file_blobs(root: Path, paths: list[str]) -> dict[str, str]:
    plain = [path for path in paths if _PLAIN_NAME.fullmatch(path)]
    blobs = _blobs_at_once(root, plain) if plain else {}
    for path in paths:
        if path not in blobs:
            blobs[path] = output(root, "hash-restored-one", "hash-object", "--", path).strip()
    return blobs


def _blobs_at_once(root: Path, paths: list[str]) -> dict[str, str]:
    options = GitRunOptions(input_data=os.fsencode("\n".join(paths) + "\n"))
    label = "policy-round:hash-restored"
    hashed = run_git(("hash-object", "--stdin-paths"), cwd=root, label=label, options=options)
    if hashed.returncode != 0:
        raise RuntimeError(hashed.stderr.strip()[:200])
    return dict(zip(paths, hashed.stdout.split(), strict=True))


def link_blob(root: Path, path: str) -> str:
    options = GitRunOptions(input_data=os.fsencode((root / path).readlink()))
    label = "policy-round:hash-restored-link"
    return run_git(
        ("hash-object", "--stdin"), cwd=root, label=label, options=options
    ).stdout.strip()


def keeps_modes(root: Path) -> bool:
    answer = _git(root, "file-modes", "config", "--type=bool", "--default=true", "core.fileMode")
    return answer.stdout.strip() != "false"


def _is_executable(path: Path) -> bool:
    return bool(path.stat().st_mode & stat.S_IXUSR)


def _untracked_not_back(root: Path, sha: str) -> frozenset[str]:
    parents = output(root, "saved-parents", "rev-list", "--parents", "--max-count=1", sha).split()
    if len(parents) <= len(("commit", "base", "index")):
        return frozenset()
    saved: dict[str, str] = {}
    links: set[str] = set()
    executable: set[str] = set()
    for row in output(root, "saved-untracked", "ls-tree", "-r", "-z", parents[-1]).split("\0"):
        details, separator, path = row.partition("\t")
        if not separator:
            continue
        mode, _kind, blob = details.split()
        saved[path] = blob
        if mode == _LINK_MODE:
            links.add(path)
        if mode == _EXECUTABLE_MODE:
            executable.add(path)
    files = [
        path
        for path in saved
        if path not in links and (root / path).is_file() and not (root / path).is_symlink()
    ]
    found = file_blobs(root, files)
    found.update((path, link_blob(root, path)) for path in links if (root / path).is_symlink())
    missing = {path for path, blob in saved.items() if found.get(path) != blob}
    if keeps_modes(root):
        missing.update(p for p in files if _is_executable(root / p) != (p in executable))
    return frozenset(missing)


def content_is_back(root: Path, sha: str) -> bool:
    saved = names(output(root, "saved-changes", *_LIST_CHANGES, f"{sha}^1", sha, "--"))
    differs = names(output(root, "compare", *_LIST_CHANGES, sha, "--"))
    return not (saved & differs or _untracked_not_back(root, sha))


def _not_back(root: Path, sha: str, *, applied: bool) -> list[str]:
    return sorted(
        _tracked_not_back(root, sha, applied=applied)
        | only_staged_not_back(root, sha)
        | _untracked_not_back(root, sha)
    )


def _finish(root: Path, sha: str, *, applied: bool, landing: Landing | None = None) -> str:
    missing = _not_back(root, sha, applied=applied)
    if missing:
        more = f" and {len(missing) - _SHOWN_PATHS} more" if len(missing) > _SHOWN_PATHS else ""
        shown = ", ".join(missing[:_SHOWN_PATHS])
        return f"these files are not back as they were saved: {shown}{more}"
    if landing is not None:
        landing.note_that_content_is_back()
    _drop(root, sha)
    return ""


def _put_back(
    root: Path, landing: Landing, sha: str, resolver: RestoreConflictResolver | None, lock: int
) -> str:
    exact = _with_lock(root, "restore", lock, "apply", "--index", sha)
    last = exact if exact.returncode == 0 else _with_lock(root, "restore", lock, "apply", sha)
    if last.returncode == 0:
        return _finish(root, sha, applied=True, landing=landing)
    if _resolve_conflicted_restore(root, sha, resolver):
        return _finish(root, sha, applied=False)
    if merged_with_landed(root, sha).returncode == 0 and not unmerged_paths(root):
        return _finish(root, sha, applied=False) and _both_reasons(exact, last)
    return _both_reasons(exact, last)


def _both_reasons(exact: GitRunResult, last: GitRunResult) -> str:
    first, second = _reason(exact), _reason(last)
    if first and second and first != second:
        return f"{first}; then: {second}"
    return first or second or "git gave no reason"


def _tell_the_next_agents(root: Path, sha: str) -> None:
    try:
        missing = _not_back(root, sha, applied=False) or [*_unmerged(root)]
        if missing:
            remember_open_work(root, sha, missing)
    except ERRORS as exc:
        logger.warning("the next agents could not be told about {}: {}", sha, exc)


def _done(root: Path, sha: str, step: Callable[[], str]) -> bool:
    try:
        reason = step()
    except ERRORS as exc:
        reason = str(exc)
    if reason:
        _tell_the_next_agents(root, sha)
        logger.error(
            "development work could not be put back completely in {} ({}). All of it stays in the "
            "stash {}. {}\n{}",
            root,
            reason,
            sha,
            how_to_get_it(root, sha),
            how_to_remove_it(root, sha),
        )
    return not reason


def _restored(
    root: Path, landing: Landing, sha: str, resolver: RestoreConflictResolver | None, lock: int
) -> bool:
    return _done(root, sha, lambda: _put_back(root, landing, sha, resolver, lock))


def _saved_blobs(root: Path, sha: str, paths: Sequence[str]) -> dict[str, str]:
    rows = output(root, "saved-blobs", "ls-tree", "-r", "-z", sha, "--", *paths).split("\0")
    entries = (row.partition("\t") for row in rows if row)
    return {path: details.split()[2] for details, _, path in entries}


def _conflicts_with_landed(root: Path, sha: str) -> frozenset[str]:
    merged = merged_with_landed(root, sha)
    if merged.returncode != 1:
        return frozenset()
    return names(merged.stdout.partition("\0")[2])


def stash_behind_conflict(root: Path, paths: Sequence[str]) -> str:
    try:
        entries = conflict_stage_entries(root, paths)
        if entries.failures:
            return ""
        if not paths:
            return ""
        theirs = {p: found[_THEIRS][1] for p, found in entries.items() if _THEIRS in found}
        return next(
            (
                sha
                for sha in _own_stashes(root)
                if _conflicts_with_landed(root, sha) == frozenset(paths)
                and _saved_blobs(root, sha, paths) == theirs
            ),
            "",
        )
    except ERRORS as exc:
        logger.warning("the stash behind the conflict could not be found: {}", exc)
        return ""


def finish_late_restore(root: Path, sha: str, paths: Sequence[str]) -> None:
    def _step() -> str:
        remember_resolved_work(root, sha, paths)
        return _finish(root, sha, applied=False)

    if sha:
        _done(root, sha, _step)


@contextmanager
def development_work_set_aside(
    root: Path, resolver: RestoreConflictResolver | None = None
) -> Iterator[bool]:
    if not list_dirty_paths(root):
        yield False
        return
    name = uuid.uuid4().hex
    message = f"{_MESSAGE} ({own_identity()} {name}) {_place(root)}"
    with begin_landing(root, name, message) as (landing, lock):
        saved = _set_aside(root, landing, resolver, lock)
        if not saved:
            landing.finish()
        try:
            yield bool(saved)
        finally:
            if saved:
                _restored(root, landing, saved, resolver, lock)
                landing.finish()


def _set_aside(
    root: Path, landing: Landing, resolver: RestoreConflictResolver | None, lock: int
) -> str:
    message = landing.message
    push = ("push", "--include-untracked", "--message", message)
    pushed = _with_lock(root, "set-aside", lock, *push)
    try:
        saved = stash_with_message(root, message)
    except ERRORS as exc:
        raise RuntimeError(
            f"the stash list could not be read ({exc}); if files are missing, they are in the "
            f"stash '{message}'"
        ) from exc
    if pushed.returncode == 0:
        return saved
    detail = (pushed.stderr or pushed.stdout).strip()[:200]
    if not saved:
        landing.finish()
        raise RuntimeError(f"could not set development work aside, nothing moved: {detail}")
    whereabouts = (
        "it is back in the working tree"
        if _restored(root, landing, saved, resolver, lock)
        else f"it is in the stash {saved}"
    )
    landing.finish()
    raise RuntimeError(f"could not set development work aside, {whereabouts}: {detail}")


def warn_of_work_left_in_a_stash(root: Path) -> None:
    name_kept_versions(root)
    try:
        stashes = ralph_stashes(root)
    except ERRORS as exc:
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
            "run was stopped while a policy round landed. {}\n{}",
            whose,
            sha,
            subject,
            how_to_get_it(root, sha),
            how_to_remove_it(root, sha),
        )
