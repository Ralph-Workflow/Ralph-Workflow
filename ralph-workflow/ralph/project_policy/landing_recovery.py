from __future__ import annotations

import errno
import os
import shlex
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git._held_back_state import worktree_git_dir
from ralph.git._lock_recovery import reap_stale_locks
from ralph.git.subprocess_runner import GitRunOptions, run_git
from ralph.pipeline._auto_integrate_recovery_git_state import common_git_dir
from ralph.project_policy.development_set_aside import (
    ERRORS,
    content_is_back,
    file_blobs,
    how_to_get_it,
    how_to_remove_it,
    keeps_modes,
    link_blob,
    merged_with_landed,
    names,
    only_staged_not_back,
    output,
    stash_with_message,
)
from ralph.project_policy.landing_copies import (
    copy_across,
    finish_landing,
    folder_for_copies,
    keep_copies,
    new_copies,
    remove_copies,
    remove_half_copies,
    settle_copies_without_a_record,
)
from ralph.project_policy.landing_lock import (
    landing_blocker,
    remove_leftover_locks,
    unfinished_landings,
)
from ralph.project_policy.restored_work import remember_open_work
from ralph.project_policy.stash_drop import drop_stash, put_back_wrongly_dropped
from ralph.workspace._whole_write import append_whole_text

if TYPE_CHECKING:
    from collections.abc import Iterable

    from ralph.project_policy.landing_lock import Landing

__all__ = ["landing_in_the_way", "put_back_after_a_stop"]

_LINK: Final = "120000"
_FILE: Final = "100644"
_PROGRAM: Final = "100755"
_SUBMODULE: Final = "160000"
_ABSENT: Final = "000000"
_BLOCKED: Final = ("", "")
_SHOWN_PATHS: Final = 5
_DISK_FULL: Final = (errno.ENOSPC, errno.EDQUOT)
_RAW: Final = ("--raw", "--no-abbrev", "--no-renames", "--no-relative", "-z")

_Entry = tuple[str, str]


@dataclass(frozen=True)
class _Change:
    before: _Entry | None
    target: _Entry | None
    source: str


def _changes(root: Path, step: str, *args: str) -> dict[str, tuple[_Entry | None, _Entry | None]]:
    fields = output(root, step, "diff", *_RAW, *args, "--").split("\0")
    found: dict[str, tuple[_Entry | None, _Entry | None]] = {}
    for details, path in zip(fields[::2], fields[1::2], strict=False):
        old_mode, new_mode, old, new, _status = details.removeprefix(":").split()
        found[path] = (
            None if old_mode == _ABSENT else (old_mode, old),
            None if new_mode == _ABSENT else (new_mode, new),
        )
    return found


def _tree(root: Path, tree: str) -> dict[str, _Entry]:
    rows = output(root, "saved-files", "ls-tree", "-r", "-z", tree).split("\0")
    parted = (row.partition("\t") for row in rows if row)
    return {path: (details.split()[0], details.split()[2]) for details, _, path in parted}


def _is_reachable(root: Path, path: str) -> bool:
    parents = list(Path(path).parents)[:-1]
    return not any((root / parent).is_symlink() or (root / parent).is_file() for parent in parents)


def _on_disk(root: Path, paths: Iterable[str], *, modes: bool) -> dict[str, _Entry | None]:
    found: dict[str, _Entry | None] = {}
    files: dict[str, str] = {}
    for path in paths:
        place = root / path
        if not _is_reachable(root, path):
            found[path] = _BLOCKED
        elif place.is_symlink():
            found[path] = (_LINK, link_blob(root, path))
        elif place.is_file():
            runs = bool(place.stat().st_mode & stat.S_IXUSR)
            files[path] = _PROGRAM if modes and runs else _FILE
        else:
            found[path] = _BLOCKED if place.exists() else None
    blobs = file_blobs(root, list(files))
    found.update((path, (mode, blobs[path])) for path, mode in files.items())
    return found


def _comparable(entry: _Entry | None, *, modes: bool) -> _Entry | None:
    if entry is None or modes or entry[0] != _PROGRAM:
        return entry
    return _FILE, entry[1]


def _planned(
    root: Path, sha: str, saved: dict[str, tuple[_Entry | None, _Entry | None]]
) -> tuple[dict[str, _Change], frozenset[str]]:
    merged = merged_with_landed(root, sha)
    if merged.returncode > 1:
        raise RuntimeError(f"git could not merge the work: {merged.stderr.strip()[:200]}")
    tree, _, conflicted = merged.stdout.partition("\0")
    still_open = names(conflicted)
    plan = {
        path: _Change(before, target, tree)
        for path, (before, target) in _changes(root, "plan", "HEAD", tree).items()
        if path not in still_open
        and _SUBMODULE not in {(before or _BLOCKED)[0], (target or _BLOCKED)[0]}
    }
    parents = output(root, "saved-parents", "rev-list", "--parents", "--max-count=1", sha).split()
    if len(parents) <= len(("commit", "base", "index")):
        return plan, still_open
    untracked = _tree(root, parents[-1])
    landed = _tree(root, "HEAD") if untracked else {}
    in_the_way: set[str] = set()
    for path, entry in untracked.items():
        now = landed.get(path)
        if now in (None, entry) or (path in saved and now == saved[path][0]):
            plan[path] = _Change(now, entry, parents[-1])
        else:
            plan.pop(path, None)
            in_the_way.add(path)
    replaced = {above for path in untracked for above in _above(path) if above in landed}
    base = _tree(root, f"{sha}^1") if replaced else {}
    for path in replaced:
        if landed[path] == base.get(path):
            plan[path] = _Change(landed[path], None, parents[-1])
        else:
            in_the_way.add(path)
    return plan, still_open | in_the_way


def _staged_copies(root: Path, folder: Path, tree: str, paths: list[str]) -> None:
    folder.mkdir(parents=True)
    options = GitRunOptions(input_data=os.fsencode("\0".join(paths)))
    result = run_git(
        (
            "--literal-pathspecs",
            f"--work-tree={folder}",
            "restore",
            f"--source={tree}",
            "--worktree",
            "--ignore-skip-worktree-bits",
            "--pathspec-from-file=-",
            "--pathspec-file-nul",
        ),
        cwd=root,
        label="policy-round:restore-files",
        options=options,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip()[:200])


def _record_done(landing: Landing, paths: Iterable[str]) -> None:
    append_whole_text(landing.journal, "".join(f"{path}\0" for path in paths))


def _already_done(landing: Landing) -> frozenset[str]:
    try:
        return names(landing.journal.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return frozenset()


def _move(root: Path, landing: Landing, source: Path, path: str) -> None:
    target = root / path
    try:
        source.replace(target)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        if source.is_symlink() or target.is_symlink():
            target.unlink(missing_ok=True)
        if source.is_symlink():
            target.symlink_to(source.readlink())
        else:
            copy_across(root, landing, source, path)


def _remove_files(root: Path, landing: Landing, plan: dict[str, _Change]) -> None:
    for path, change in plan.items():
        if change.target is None:
            (root / path).unlink(missing_ok=True)
            _record_done(landing, [path])


def _write_files(
    root: Path, scratch: Path, landing: Landing, plan: dict[str, _Change], deletions: set[str]
) -> None:
    _remove_files(root, landing, plan)
    with new_copies(scratch, landing.name) as folder:
        for number, source in enumerate(sorted({change.source for change in plan.values()})):
            paths = [p for p, c in plan.items() if c.source == source and c.target is not None]
            if paths:
                _staged_copies(root, folder / str(number), source, paths)
            for path in paths:
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                for emptied in _folders_in(path, deletions):
                    if _is_real_folder(root / emptied):
                        (root / emptied).rmdir()
                _move(root, landing, folder / str(number) / path, path)
                _record_done(landing, [path])


def _above(path: str) -> list[str]:
    return [parent.as_posix() for parent in list(Path(path).parents)[:-1]]


def _folders_in(place: str, deletions: Iterable[str]) -> list[str]:
    inside = {
        above for path in deletions for above in _above(path) if above.startswith(f"{place}/")
    }
    return [*sorted(inside, key=len, reverse=True), place]


def _is_real_folder(place: Path) -> bool:
    return place.is_dir() and not place.is_symlink()


def _can_be_freed(root: Path, path: str, removed: set[str], deletions: set[str]) -> bool:
    files = {
        above for above in _above(path) if (root / above).is_symlink() or (root / above).is_file()
    }
    if files:
        return files <= removed
    folders = [folder for folder in _folders_in(path, deletions) if _is_real_folder(root / folder)]
    children = {
        child.relative_to(root).as_posix()
        for folder in folders
        for child in (root / folder).iterdir()
    }
    return path in folders and children <= removed | set(folders)


def _without_halves(
    to_write: dict[str, _Change], still_open: frozenset[str]
) -> tuple[dict[str, _Change], frozenset[str]]:
    while True:
        above_open = {above for path in still_open for above in _above(path)}
        halves = {
            path
            for path in to_write
            if path in above_open or not still_open.isdisjoint(_above(path))
        }
        if not halves:
            return to_write, still_open
        to_write = {path: change for path, change in to_write.items() if path not in halves}
        still_open |= halves


def _is_in_place(root: Path, plan: dict[str, _Change], *, modes: bool) -> bool:
    return all(
        found == _comparable(plan[path].target, modes=modes)
        or (plan[path].target is None and found == _BLOCKED)
        for path, found in _on_disk(root, plan, modes=modes).items()
    )


def _put_back_files(root: Path, scratch: Path, landing: Landing, sha: str) -> frozenset[str]:
    saved = _changes(root, "saved-work", f"{sha}^1", sha)
    plan, still_open = _planned(root, sha, saved)
    done = _already_done(landing)
    modes = keeps_modes(root)
    disk = _on_disk(root, [path for path in plan if path not in done], modes=modes)
    to_write: dict[str, _Change] = {}
    brought_back: list[str] = []
    already_there: list[str] = []
    blocked: dict[str, _Change] = {}
    for path, found in disk.items():
        change = plan[path]
        target = _comparable(change.target, modes=modes)
        before = _comparable(change.before, modes=modes)
        own = _comparable(saved[path][1], modes=modes) if path in saved else None
        if found == target or (target is None and found == _BLOCKED):
            already_there.append(path)
        elif found == _BLOCKED:
            blocked[path] = change
        elif target is None and found != before:
            still_open |= {path}
        elif found is None or found in (before, own):
            to_write[path] = change
            if found is None and before is not None:
                brought_back.append(path)
        else:
            still_open |= {path}
    removed = {path for path, change in to_write.items() if change.target is None}
    deletions = {path for path, change in plan.items() if change.target is None}
    for path, change in blocked.items():
        if _can_be_freed(root, path, removed, deletions):
            to_write[path] = change
        else:
            still_open |= {path}
    to_write, still_open = _without_halves(to_write, still_open)
    _record_done(landing, already_there)
    _write_files(root, scratch, landing, to_write, deletions)
    if not still_open and _is_in_place(root, plan, modes=modes):
        landing.note_that_content_is_back()
    if brought_back:
        logger.info(
            "these files were missing and are back with the work of the stopped run: {}",
            _shown(brought_back),
        )
    return still_open


def _put_back_index(root: Path, sha: str, still_open: frozenset[str]) -> None:
    staged = _changes(root, "saved-index", f"{sha}^1", f"{sha}^2")
    if not staged:
        return
    untouchable = (
        still_open
        | names(output(root, "landed", "diff", "--name-only", "-z", f"{sha}^1", "HEAD", "--"))
        | names(output(root, "index", "diff", "--name-only", "-z", "--cached", "HEAD", "--"))
    )
    rows = [
        f"{_ABSENT} {'0' * len(sha)}\t{path}\0" if entry is None else f"{' '.join(entry)}\t{path}\0"
        for path, (_, entry) in staged.items()
        if path not in untouchable
    ]
    if not rows:
        return
    result = run_git(
        ("update-index", "-z", "--index-info"),
        cwd=root,
        label="policy-round:restore-index",
        options=GitRunOptions(input_data=os.fsencode("".join(rows))),
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip()[:200])


def _shown(paths: Iterable[str]) -> str:
    listed = sorted(paths)
    more = f" and {len(listed) - _SHOWN_PATHS} more" if len(listed) > _SHOWN_PATHS else ""
    return f"{', '.join(listed[:_SHOWN_PATHS])}{more}"


def _try_again(root: Path, landing: Landing, sha: str, exc: Exception) -> str:
    reason = str(exc).strip() or "git gave no reason"
    full = isinstance(exc, OSError) and exc.errno in _DISK_FULL
    full = full or any(os.strerror(code) in reason for code in _DISK_FULL)
    give_up = shlex.join(("rm", str(landing.record.resolve())))
    saved = (
        f"Nothing is lost: commit {sha} in the stash list holds all of it"
        if sha
        else f'It is not certain whether the stash list still has the entry "{landing.message}"'
    )
    return (
        f"{'the disk is full; ' if full else ''}the uncommitted work of a stopped run could not "
        f"be put back in {root}: {reason}. {saved}, and the next start tries again. To start "
        f"without it instead, run `{give_up}`; this changes nothing in the stash list. "
        f"{how_to_get_it(root, sha) if sha else ''}"
    ).strip()


def _back_but_not_confirmed(root: Path, scratch: Path, landing: Landing, exc: Exception) -> str:
    finish_landing(scratch, landing)
    return (
        f"The uncommitted work of a stopped run is back in {root}. Its stash could not be cleaned "
        f'up ({exc}); if the stash list still has the entry "{landing.message}", it stays there'
    )


def _saved_entry(root: Path, message: str) -> str | None:
    common = common_git_dir(root)
    if common is None or not (common / "HEAD").is_file() or (common / "reftable").exists():
        return None
    try:
        rows = (common / "logs" / "refs" / "stash").read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        packed = common / "packed-refs"
        in_use = (common / "refs" / "stash").exists() or (
            packed.exists() and " refs/stash" in packed.read_text(encoding="utf-8")
        )
        return None if in_use else ""
    for row in rows.splitlines():
        details, _, subject = row.partition("\t")
        if subject.endswith(f": {message}"):
            return details.split()[1]
    return ""


def _find_stash(root: Path, message: str) -> str:
    try:
        return stash_with_message(root, message)
    except ERRORS as exc:
        found = _saved_entry(root, message)
        if found is None:
            raise
        logger.warning("the stash list was read from git's own files, because git failed: {}", exc)
        return found


def _dropped(root: Path, sha: str) -> bool:
    try:
        return drop_stash(root, sha)
    except ERRORS as exc:
        logger.warning("the stash {} could not be removed: {}", sha, exc)
        return False


def _put_back(root: Path, scratch: Path, landing: Landing, sha: str) -> str:
    try:
        still_open = _put_back_files(root, scratch, landing, sha)
        _put_back_index(root, sha, still_open)
        still_open |= only_staged_not_back(root, sha)
    except ERRORS:
        if not (landing.content_is_back or content_is_back(root, sha)):
            raise
        landing.note_that_content_is_back()
        still_open = only_staged_not_back(root, sha)
    if still_open:
        remember_open_work(root, sha, sorted(still_open))
    notice = ""
    if still_open:
        notice = (
            f"Uncommitted work of the stopped run was put back, except for these files: "
            f"{_shown(still_open)} (a landed commit or somebody else changed them, "
            f"or git was stopped while it wrote them). Nothing is lost: commit {sha} in the stash list "
            f"holds the saved version of everything, and the next development agent is asked to "
            f"bring in what is missing. {how_to_get_it(root, sha)}\n{how_to_remove_it(root, sha)}"
        )
    elif _dropped(root, sha):
        logger.info("the uncommitted work of a stopped run is back in {}", root)
    else:
        logger.warning(
            "all work is back in {}, but {} is still in the stash list. {}",
            root,
            sha,
            how_to_remove_it(root, sha),
        )
    finish_landing(scratch, landing)
    return notice


def _index_lock(root: Path) -> str:
    git_dir = worktree_git_dir(root)
    if git_dir is None or not (git_dir / "index.lock").exists():
        return ""
    reap_stale_locks(git_dir, operation="landing-recovery", include_sibling_worktrees=False)
    lock = git_dir / "index.lock"
    if not lock.exists():
        return ""
    return (
        f"{lock} exists, and it is not certain that no git process uses it. If none does, remove "
        f"it with `{shlex.join(('rm', str(lock)))}`"
    )


def landing_in_the_way(root: Path) -> str:
    for landing in unfinished_landings(root):
        blocker = landing_blocker(landing)
        if blocker:
            return blocker
    try:
        put_back_wrongly_dropped(root)
    except ERRORS as exc:
        logger.warning(
            "a stash that a stopped run removed by mistake is not back yet; the next start tries "
            "again: {}",
            exc,
        )
    return ""


def _put_back_or_explain(root: Path, scratch: Path, landing: Landing) -> tuple[str, list[str]]:
    sha = ""
    try:
        sha = _find_stash(root, landing.message)
        if not sha:
            kept = [] if landing.content_is_back else keep_copies(scratch, landing.name)
            finish_landing(scratch, landing)
            return "", kept
        remove_copies(scratch, landing.name)
        blocker = _index_lock(root)
        if landing.content_is_back:
            blocker = ""
        notice = "" if blocker else _put_back(root, scratch, landing, sha)
    except ERRORS as exc:
        if not landing.content_is_back:
            return _try_again(root, landing, sha, exc), []
        return "", [_back_but_not_confirmed(root, scratch, landing, exc)]
    return blocker, [notice] if notice else []


def put_back_after_a_stop(root: Path) -> tuple[str, list[str]]:
    remove_leftover_locks(root)
    remove_half_copies(root)
    blocker, notices = _put_back_all(root, folder_for_copies(root))
    for reason in remove_half_copies(root):
        logger.warning("{}. The next start tries again", reason)
    return blocker, notices


def _put_back_all(root: Path, scratch: Path) -> tuple[str, list[str]]:
    notices = settle_copies_without_a_record(root, scratch)
    for landing in unfinished_landings(root):
        blocker, said = _put_back_or_explain(root, scratch, landing)
        notices.extend(said)
        if blocker:
            return blocker, notices
    return "", notices
