from __future__ import annotations

import stat
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git.git_call_policy import GIT_CALL_FAILURES
from ralph.git.git_file_list import without_entries_behind_links
from ralph.git.kept_versions import (
    KEPT_VERSIONS_PREFIX,
    build_tree,
    keep_versions,
    store_files,
)
from ralph.git.live_git_process import git_may_be_at_work
from ralph.git.rebase.half_started_rebase import (
    SCRATCH_PREFIX,
    end_half_started_rebase,
    way_out_of_half_started_rebase,
)
from ralph.git.subprocess_runner import GitRunOptions, run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_bytes_if_changed, write_text_if_changed

if TYPE_CHECKING:
    import os
    from collections.abc import Iterable

    from ralph.git.rebase.half_started_rebase import HalfStartedRebase

__all__ = ["undo_half_started_rebase"]

_GITLINK: Final = "160000"
_LINK: Final = "120000"
_ATTRIBUTES: Final = ".gitattributes"
_SHOWN: Final = 5
_KEPT_AS: Final = "half-rebase"
_ONLY_NAMED_FILES: Final = ("--literal-pathspecs", "-c", "submodule.recurse=false")

type _Entries = dict[str, tuple[str, str]]


class _NotProvenError(RuntimeError):
    pass


class _StoppedHalfwayError(RuntimeError):
    def __init__(self, kept: str, cause: BaseException) -> None:
        super().__init__(str(cause))
        self.kept = kept


def undo_half_started_rebase(root: Path, half: HalfStartedRebase) -> str:
    try:
        if git_may_be_at_work(root, half.folder.parent):
            raise _NotProvenError("a git process is at work here")
        if half.files_may_have_changed and half.onto:
            _put_files_back(root, half)
        end_half_started_rebase(root)
    except _StoppedHalfwayError as exc:
        done = (
            "Ralph began to put the files back and could not finish; all versions it found are "
            f"kept in {exc.kept}."
        )
        return f"{way_out_of_half_started_rebase(half, done=done)}. Ralph stopped because: {exc}"
    except GIT_CALL_FAILURES as exc:
        return (
            f"{way_out_of_half_started_rebase(half)}. Ralph does not do it, because this is not "
            f"safe yet: {exc}"
        )
    return ""


def _put_files_back(root: Path, half: HalfStartedRebase) -> None:
    before = _entries(root, half.started_at)
    after = _entries(root, half.onto)
    paths = sorted(
        path for path in before.keys() | after.keys() if before.get(path) != after.get(path)
    )
    seen = _look(root, half, paths)
    seen_index = _stamp(half.folder.parent, "index")
    index_moved = _index_is_of_the_target(root, half)
    _refuse_submodules_that_move(root, paths, before, after)
    with tempfile.TemporaryDirectory(dir=half.folder, prefix=SCRATCH_PREFIX) as made:
        old, new = Path(made, "old"), Path(made, "new")
        _let_git_write(root, half, old, before, paths)
        _let_git_write(root, half, new, after, paths)
        strange = [
            path
            for path in paths
            if not any(_written_by_git(root, side, path) for side in (old, new))
            and not _only_holds(root, path, paths)
        ]
        if strange:
            raise _NotProvenError(f"somebody changed these files since: {_shown(strange)}")
        wrong = [path for path in paths if not _same(root, old, path)]
        kept = _keep(root, half, wrong) if wrong or index_moved else ""
        if _stamp(half.folder.parent, "index") != seen_index:
            raise _NotProvenError("the index is changing right now")
        try:
            _git(root, "read-tree", half.started_at)
            if _look(root, half, paths) != seen:
                raise _NotProvenError("the files or the branch are changing right now")
            _restore(root, wrong, before)
            left = [path for path in paths if not _same(root, old, path)]
            if left or _git(root, "diff-index", "--cached", "--name-only", half.started_at):
                raise _NotProvenError(f"these files are not as before: {_shown(left)}")
        except GIT_CALL_FAILURES as exc:
            if not kept:
                raise
            raise _StoppedHalfwayError(kept, exc) from exc
    if kept:
        logger.warning(
            "git was stopped while it began a rebase of {}. {} file(s) are as before the rebase "
            "again; what git had left there is kept in {} under `worktree/`",
            half.branch,
            len(wrong),
            kept,
        )


def _entries(root: Path, commit: str) -> _Entries:
    found: _Entries = {}
    for line in _git(root, "ls-tree", "-r", "-z", "--full-tree", commit).split("\0"):
        entry, tab, path = line.partition("\t")
        if tab:
            mode, _kind, oid = entry.split(" ")
            found[path] = (mode, oid)
    return found


def _look(root: Path, half: HalfStartedRebase, paths: list[str]) -> tuple[object, ...]:
    return (
        _git(root, "rev-parse", "--symbolic-full-name", "HEAD", "HEAD^{commit}"),
        sorted(
            (entry.name, _stamp(half.folder, entry.name))
            for entry in half.folder.iterdir()
            if not entry.name.startswith(SCRATCH_PREFIX)
        ),
        [_stamp(root, path) for path in paths],
    )


def _seen(top: Path, path: str) -> os.stat_result | None:
    if path not in without_entries_behind_links(top, (path,)):
        return None
    try:
        return (top / path).lstat()
    except (FileNotFoundError, NotADirectoryError):
        return None


def _stamp(top: Path, path: str) -> tuple[int, ...]:
    seen = _seen(top, path)
    if seen is None:
        return ()
    if stat.S_ISDIR(seen.st_mode):
        return (seen.st_mode,)
    return (seen.st_mode, seen.st_ino, seen.st_size, seen.st_mtime_ns)


def _index_is_of_the_target(root: Path, half: HalfStartedRebase) -> bool:
    flags = {line[:1] for line in _git(root, "ls-files", "-v", "-z").split("\0") if line}
    if flags - {"H"}:
        raise _NotProvenError("the index hides changes of some files, see `git ls-files -v`")
    moved = bool(_git(root, "diff-index", "--cached", "--name-only", half.started_at))
    if moved and _git(root, "diff-index", "--cached", "--name-only", half.onto):
        raise _NotProvenError("the index holds changes of neither branch")
    return moved


def _refuse_submodules_that_move(
    root: Path, paths: list[str], before: _Entries, after: _Entries
) -> None:
    modules = [
        path
        for path in paths
        if _GITLINK in (before.get(path, ("",))[0], after.get(path, ("",))[0])
    ]
    if modules:
        raise _NotProvenError(f"submodules differ between the branches: {_shown(modules)}")


def _let_git_write(
    root: Path, half: HalfStartedRebase, side: Path, entries: _Entries, paths: list[str]
) -> None:
    own = side.with_suffix(".git")
    own.mkdir(parents=True)
    side.mkdir()
    wanted = {path for path in paths if path in entries}
    wanted |= {path for path in entries if path.rpartition("/")[2] == _ATTRIBUTES}
    if not wanted:
        return
    common = (root / _git(root, "rev-parse", "--git-common-dir").removesuffix("\n")).resolve()
    write_text_if_changed(DEFAULT_FILE_BACKEND, own / "commondir", f"{common}\n")
    write_text_if_changed(DEFAULT_FILE_BACKEND, own / "HEAD", f"{half.started_at}\n")
    settings = half.folder.parent / "config.worktree"
    if settings.exists():
        write_bytes_if_changed(DEFAULT_FILE_BACKEND, own / settings.name, settings.read_bytes())
    rows = [(path, entries[path][0], "blob", entries[path][1]) for path in sorted(wanted)]
    _git(
        root,
        f"--git-dir={own}",
        f"--work-tree={side}",
        "-c",
        "core.sparseCheckout=false",
        "read-tree",
        "--reset",
        "-u",
        build_tree(root, rows),
    )


def _written_by_git(root: Path, side: Path, path: str) -> bool:
    found, written = _seen(root, path), _seen(side, path)
    if found is None:
        return True
    if written is None or not _same_kind(found.st_mode, written.st_mode):
        return False
    if stat.S_ISLNK(found.st_mode):
        return (root / path).readlink() == (side / path).readlink()
    return (side / path).read_bytes().startswith((root / path).read_bytes())


def _same_kind(mode: int, expected: int) -> bool:
    return (
        not stat.S_ISDIR(mode)
        and stat.S_IFMT(mode) == stat.S_IFMT(expected)
        and mode & stat.S_IXUSR == expected & stat.S_IXUSR
    )


def _same(root: Path, side: Path, path: str) -> bool:
    found, written = _seen(root, path), _seen(side, path)
    if found is None or stat.S_ISDIR(found.st_mode):
        return written is None or stat.S_ISDIR(written.st_mode)
    return (
        written is not None
        and _written_by_git(root, side, path)
        and (stat.S_ISLNK(found.st_mode) or found.st_size == written.st_size)
    )


def _only_holds(root: Path, path: str, paths: list[str]) -> bool:
    folder = root / path
    return (
        folder.is_dir()
        and not folder.is_symlink()
        and all(
            str(inside.relative_to(root)) in paths
            for inside in folder.rglob("*")
            if inside.is_symlink() or not inside.is_dir()
        )
    )


def _keep(root: Path, half: HalfStartedRebase, wrong: list[str]) -> str:
    found = _stored(root, wrong)
    return _kept_today(root, half, found) or keep_versions(
        root,
        _KEPT_AS,
        {"worktree": found},
        message=f"found after git was stopped while it began a rebase of {half.branch}",
        parents=(half.started_at, half.onto),
    )


def _kept_today(root: Path, half: HalfStartedRebase, found: _Entries) -> str:
    rows = [(f"worktree/{path}", mode, "blob", oid) for path, (mode, oid) in found.items()]
    same = f"{build_tree(root, rows)} {half.started_at} {half.onto}"
    today = f"{KEPT_VERSIONS_PREFIX}{_KEPT_AS}/{datetime.now(UTC).date().isoformat()}_"
    kept = _git(root, "for-each-ref", "--format=%(tree) %(parent) %(refname)", f"{today}*")
    return next(
        (line.removeprefix(same).strip() for line in kept.splitlines() if line.startswith(same)),
        "",
    )


def _stored(root: Path, paths: list[str]) -> _Entries:
    modes = {path: stamp[0] for path in paths if (stamp := _stamp(root, path))}
    regular = [path for path, mode in modes.items() if stat.S_ISREG(mode)]
    oids = store_files(root, regular)
    stored = {
        path: ("100755" if modes[path] & stat.S_IXUSR else "100644", oids[path]) for path in regular
    }
    for path, mode in modes.items():
        if stat.S_ISLNK(mode):
            target = str((root / path).readlink())
            oid = _git(root, "hash-object", "-w", "--stdin", text=target).strip()
            stored[path] = (_LINK, oid)
    return stored


def _restore(root: Path, wrong: list[str], before: _Entries) -> None:
    for path in wrong:
        found = _seen(root, path)
        if path not in before and found is not None and not stat.S_ISDIR(found.st_mode):
            (root / path).unlink()
            _remove_empty_folders(root, (root / path).parent)
    back = [path for path in wrong if path in before]
    attributes = [path for path in back if path.rpartition("/")[2] == _ATTRIBUTES]
    for names in (attributes, [path for path in back if path not in attributes]):
        if names:
            _git(
                root,
                *_ONLY_NAMED_FILES,
                "checkout-index",
                "--force",
                "-z",
                "--stdin",
                text="".join(f"{name}\0" for name in names),
            )


def _remove_empty_folders(root: Path, folder: Path) -> None:
    while folder != root and folder.is_relative_to(root) and not any(folder.iterdir()):
        folder.rmdir()
        folder = folder.parent


def _shown(paths: Iterable[str]) -> str:
    names = list(paths)
    more = len(names) - _SHOWN
    return ", ".join(names[:_SHOWN]) + (f" and {more} more" if more > 0 else "")


def _git(root: Path, *args: str, text: str | None = None) -> str:
    options = GitRunOptions(text=False, undecodable="surrogateescape", input_data=text)
    answer = run_git(args, cwd=root, label="half-rebase:undo", options=options)
    if answer.returncode != 0:
        raise RuntimeError(f"`git {args[0]}` failed: {answer.stderr.strip()[:200]}")
    return answer.stdout
