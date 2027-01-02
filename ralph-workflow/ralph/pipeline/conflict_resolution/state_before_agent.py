from __future__ import annotations

import shlex
import stat
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git.git_call_policy import GIT_CALL_FAILURES
from ralph.git.git_file_list import without_entries_behind_links
from ralph.git.kept_versions import KEPT_FOR, keep_versions, store_files
from ralph.git.subprocess_runner import GitRunOptions, run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_bytes_if_changed
from ralph.pipeline.conflict_resolution.stray_paths import is_ralph_workspace_path

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping
    from pathlib import Path

__all__ = [
    "StateBeforeAgent",
    "only_the_resolution_is_left",
    "put_back_unrequested",
    "record_state_before_agent",
    "versions_to_keep",
]

_MODULE: Final = "160000"
_GONE: Final = ("gone", "")
_LINK: Final = "120000"
_SHOWN: Final = 5
_PRIVATE: Final = 0o600
_USUAL: Final = (0o644, 0o755)
_KEPT_AS: Final = "conflict-round"
_FLAGS: Final[Mapping[str, tuple[str, ...]]] = {
    "S": ("--skip-worktree",),
    "h": ("--assume-unchanged",),
    "s": ("--skip-worktree", "--assume-unchanged"),
}


@dataclass(frozen=True)
class StateBeforeAgent:
    index: Mapping[str, tuple[str, ...]]
    edited: Mapping[str, tuple[str, str]]
    untracked: frozenset[tuple[str, int, int]]
    ignored: frozenset[str]
    permissions: Mapping[str, int]


def record_state_before_agent(root: Path) -> StateBeforeAgent | None:
    try:
        index = _index(root)
        edited, untracked = _status(root)
        ignored = _ignored(root)
        return StateBeforeAgent(
            index,
            _files(root, edited),
            _sizes_and_times(root, untracked | ignored),
            ignored,
            _permissions(root, index),
        )
    except GIT_CALL_FAILURES as exc:
        logger.warning("conflict_resolution: could not record the worktree: {}", exc)
        return None


def put_back_unrequested(
    root: Path, before: StateBeforeAgent, scope: Collection[str]
) -> tuple[list[str], list[str], list[str]] | None:
    try:
        untracked = _changed_untracked_files(root, before, scope)
        staged = _staged_differently(root, before, scope)
        edited, new, no_longer_ignored = _changed_files(root, before, scope, staged)
        if not (staged or edited or new):
            _put_permissions_back(root, before, scope)
            _tell_files_no_longer_ignored(no_longer_ignored)
            return [], [], []
        kept = {*staged, *edited, *new}
        stamps = {path: _stamp(root, path) for path in _not_there(before, kept)}
        ref = _keep(root, before, staged, kept)
        if ref is None:
            return [], [], sorted(kept)
        if staged:
            _write_index(root, before, staged)
            edited, new, _ = _changed_files(root, before, scope)
        new = sorted({*new, *_new_files_that_were_staged(root, before, staged)})
        stays = _put_back(root, before, edited, new, stamps)
        _put_permissions_back(root, before, {*scope, *stays})
        wrongly_staged = _staged_differently(root, before, scope)
        _tell_unstaged_files(before, {*staged}.difference(wrongly_staged, untracked))
        still_edited, _, no_longer_ignored = _changed_files(root, before, scope)
        _tell_files_no_longer_ignored(no_longer_ignored)
        _tell_how_folders_come_back(root, ref, {*edited}.difference(still_edited, stays), stamps)
    except GIT_CALL_FAILURES as exc:
        logger.warning("conflict_resolution: could not compare the worktree: {}", exc)
        return None
    beside = {path for path in still_edited if _module(before, path)} - {*wrongly_staged, *stays}
    stuck = frozenset({*wrongly_staged, *still_edited, *stays} - beside)
    put_back = {path for path in {*staged, *edited, *new} - beside if not _is_in(stuck, path)}
    return sorted(put_back), sorted(beside), sorted(stuck)


def only_the_resolution_is_left(
    put_back: tuple[list[str], list[str], list[str]] | None, place: str
) -> bool:
    if put_back is None:
        return False
    _, left, stuck = put_back
    if left:
        logger.warning(
            "conflict_resolution: resolver changed submodule(s) at {}: {}; they were not "
            "reverted, but the commit does not contain the change",
            place,
            left,
        )
    if stuck:
        logger.warning(
            "conflict_resolution: resolver changed unrequested path(s) at {}: {}; they could "
            "not be reverted, rejecting the resolution",
            place,
            stuck,
        )
    return not stuck


def _keep(
    root: Path, before: StateBeforeAgent, staged: list[str], paths: Collection[str]
) -> str | None:
    names = sorted(_not_there(before, paths))
    if not names:
        return ""
    shown = _first_names(names)
    try:
        files = _files(root, names)
        parts = {"files": {path: file for path, file in files.items() if file[0].isdigit()}}
        parts |= _staged_versions(_index(root), {*staged}.intersection(names))
        notes = [f"deleted: {path}" for path, file in files.items() if file == _GONE]
        notes += [
            f"mode {mode:04o}: {path}"
            for path, mode in _permissions(root, parts["files"]).items()
            if mode not in _USUAL
        ]
        ref = keep_versions(root, _KEPT_AS, parts, message="\n".join(notes))
    except GIT_CALL_FAILURES as exc:
        logger.warning(
            "conflict_resolution: {} path(s) outside the conflict changed: {}; nothing was put "
            "back, because their versions could not be kept: {}",
            len(names),
            shown,
            exc,
        )
        return None
    logger.warning(
        "conflict_resolution: {} path(s) outside the conflict changed: {}. Ralph Workflow now tries "
        "to put them back to their state before the round, and another message names what it could "
        "not put back. Their files are kept in {ref} for {days} days: `git show {ref}` "
        "names what was deleted and unusual file modes, `git show {ref}:files/<path>` prints a file and "
        "`git show {ref}:staged/<path>` its staged version",
        len(names),
        shown,
        ref=ref,
        days=KEPT_FOR.days,
    )
    return ref


def _put_back(
    root: Path,
    before: StateBeforeAgent,
    edited: list[str],
    new: list[str],
    stamps: Mapping[str, tuple[int, ...] | None],
) -> set[str]:
    places = frozenset(edited)
    stays = {
        path for path in new if not _is_in(places, path) and not _is_empty_now(root, path, stamps)
    }
    from_index: list[str] = []
    for path in edited:
        file = root / path
        kind, content = before.edited.get(path, (_MODULE, _module(before, path)))
        if content and kind == _MODULE:
            if _is_folder(file) and (file / ".git").exists() and not _in_the_way_of(root, path):
                _try(file, "checkout", "--quiet", "--detach", content, above=root)
            else:
                stays.add(path)
            continue
        text = _try(root, "cat-file", "blob", content) if kind.isdigit() and content else ""
        known = path not in before.edited or kind == _GONE[0] or kind.isdigit()
        if text is None or not known or not _is_empty_now(root, path, stamps):
            stays.add(path)
        elif path not in before.edited:
            from_index.append(path)
        elif kind != _GONE[0]:
            _write_into_empty_place(file, kind, text)
    if from_index:
        _try(root, "checkout-index", "-z", "--stdin", text=_lines(from_index))
    _tell_what_stays(root, stays)
    return stays


def _is_empty_now(root: Path, path: str, stamps: Mapping[str, tuple[int, ...] | None]) -> bool:
    place = root / path
    if _in_the_way_of(root, path):
        return False
    if not _is_folder(place):
        return _is_removed(root, path, stamps)
    inside = [
        str((folder / name).relative_to(root))
        for folder, _folders, names in place.walk(on_error=_give_up)
        for name in names
    ]
    return (
        all(_is_unchanged(root, name, stamps) for name in inside)
        and all(_is_removed(root, name, stamps) for name in inside)
        and _removed_empty_folder(place)
    )


def _is_removed(root: Path, path: str, stamps: Mapping[str, tuple[int, ...] | None]) -> bool:
    if not _is_unchanged(root, path, stamps):
        return False
    if stamps[path]:
        (root / path).unlink()
    return True


def _removed_empty_folder(folder: Path) -> bool:
    try:
        for inner, _folders, _files_in_it in folder.walk(top_down=False):
            inner.rmdir()
    except OSError:
        return False
    return True


def _give_up(error: OSError) -> None:
    raise error


def _is_unchanged(root: Path, path: str, stamps: Mapping[str, tuple[int, ...] | None]) -> bool:
    if path not in stamps:
        return False
    kept, now = stamps[path], _stamp(root, path)
    if kept is None or now is None:
        return kept is now
    return bool(kept) and now[: len(kept)] == kept


def _stamp(root: Path, path: str) -> tuple[int, ...] | None:
    if _in_the_way_of(root, path):
        return None
    try:
        found = (root / path).lstat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    if not (stat.S_ISREG(found.st_mode) or stat.S_ISLNK(found.st_mode)):
        return ()
    changed = (found.st_ctime_ns,) if found.st_nlink == 1 else ()
    return found.st_mode, found.st_ino, found.st_size, found.st_mtime_ns, *changed


def _write_into_empty_place(file: Path, mode: str, text: str) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    if mode == _LINK:
        file.symlink_to(text)
        return
    file.touch(mode=_PRIVATE, exist_ok=False)
    write_bytes_if_changed(
        DEFAULT_FILE_BACKEND, file, text.encode("utf-8", errors="surrogateescape")
    )


def _tell_what_stays(root: Path, paths: set[str]) -> None:
    if names := sorted({_in_the_way_of(root, path) or path for path in paths}):
        logger.warning(
            "conflict_resolution: {} path(s) stay as they are now and are not put back: {}. Ralph "
            "Workflow only removes what it could keep completely. An ignored file, a git repository "
            "or a changed submodule can be the reason, or a change after the versions were kept",
            len(names),
            _first_names(names),
        )


def _first_names(names: list[str]) -> str:
    return ", ".join(names[:_SHOWN]) + (", ..." if len(names) > _SHOWN else "")


def _tell_how_folders_come_back(
    root: Path,
    ref: str,
    places: set[str],
    stamps: Mapping[str, tuple[int, ...] | None],
) -> None:
    folders = {
        str(above) for path in stamps if stamps[path] for above in PurePosixPath(path).parents
    }
    for folder in sorted(places & folders):
        place = shlex.quote(f"{root / folder}.saved")
        git_dir = shlex.quote(_git(root, "rev-parse", "--absolute-git-dir").removesuffix("\n"))
        logger.warning(
            "conflict_resolution: the folder '{}' stood where a file or link was before the round, "
            "which is back now. Its files are kept, empty folders in it are not. To get them into "
            "a new folder, run `mkdir {} && cd {} && git --git-dir={} --work-tree=. restore "
            "--worktree --source={} -- .`. Git attributes and settings can change line "
            "endings there; `git show {}/<path>` prints the exact content",
            folder,
            place,
            place,
            git_dir,
            shlex.quote(f"{ref}:files/{folder}"),
            f"{ref}:files/{folder}",
        )


def versions_to_keep(root: Path, before: StateBeforeAgent) -> dict[str, dict[str, tuple[str, str]]]:
    staged = _git(root, "diff-index", "--cached", "--name-only", "--no-renames", "-z", "HEAD")
    files = {path: file for path, file in before.edited.items() if file[0].isdigit()}
    return {"files": files, **_staged_versions(before.index, staged.split("\0"))}


def _staged_versions(
    index: Mapping[str, tuple[str, ...]], paths: Iterable[str]
) -> dict[str, dict[str, tuple[str, str]]]:
    parts: dict[str, dict[str, tuple[str, str]]] = {}
    for path in paths:
        for entry in index.get(path, ()):
            _, mode, oid, stage = entry.split(" ")
            part = "staged" if stage == "0" else f"stage-{stage}"
            parts.setdefault(part, {})[path] = (mode, oid)
    return parts


def _new_files_that_were_staged(
    root: Path, before: StateBeforeAgent, staged: list[str]
) -> list[str]:
    paths = [
        path for path in _not_there(before, _unrequested(staged, ())) if path not in before.index
    ]
    return sorted({*_files_git_would_add(root, paths)} & {*paths})


def _staged_differently(root: Path, before: StateBeforeAgent, scope: Collection[str]) -> list[str]:
    index = _index(root)
    return sorted(
        path
        for path in {*before.index, *index}
        if path not in scope and before.index.get(path) != index.get(path)
    )


def _changed_files(
    root: Path, before: StateBeforeAgent, scope: Collection[str], staged: Collection[str] = ()
) -> tuple[list[str], list[str], list[str]]:
    edited, untracked = _status(root)
    changed = edited - before.edited.keys()
    now = _files(root, before.edited)
    changed |= {path for path, file in before.edited.items() if now[path] != file}
    modes = _permissions(root, before.permissions)
    changed |= {
        path
        for path, mode in modes.items()
        if mode != before.permissions[path] and (root / path).lstat().st_nlink > 1
    }
    in_the_way = _what_is_in_the_way(root, before, {*staged, *changed})
    new = _not_there(before, _unrequested(untracked | in_the_way, scope))
    return (
        _unrequested(changed, scope),
        [path for path in new if not _is_folder(root / path)],
        sorted(path for path in untracked if _is_in(before.ignored, path)),
    )


def _in_the_way_of(root: Path, path: str) -> str:
    for folder in reversed(PurePosixPath(path).parents):
        place = root / folder
        if folder.name and (place.is_symlink() or (place.exists() and not place.is_dir())):
            return str(folder)
    return ""


def _what_is_in_the_way(root: Path, before: StateBeforeAgent, paths: Iterable[str]) -> set[str]:
    wanted = [path for path in paths if path in before.index]
    obstacles = {path: _in_the_way_of(root, path) for path in wanted}
    places = {obstacle or path for path, obstacle in obstacles.items()}
    links = {
        place for place in places.intersection(obstacles.values()) if (root / place).is_symlink()
    }
    others = {place for place in places - links if place not in wanted or _is_folder(root / place)}
    return {*links, *_files_git_would_add(root, sorted(others))}


def _files_git_would_add(root: Path, paths: list[str]) -> list[str]:
    if not paths:
        return []
    listed = _git(
        root,
        "--literal-pathspecs",
        "ls-files",
        "--others",
        "--exclude-standard",
        "-z",
        "--",
        *paths,
    )
    return [path for path in listed.split("\0") if path]


def _not_there(before: StateBeforeAgent, paths: Iterable[str]) -> list[str]:
    known = before.ignored.union(path for path, _size, _time in before.untracked)
    return [path for path in paths if not _is_in(known, path)]


def _is_in(known: frozenset[str], path: str) -> bool:
    return not known.isdisjoint((path, *map(str, PurePosixPath(path).parents)))


def _is_folder(file: Path) -> bool:
    return file.is_dir() and not file.is_symlink()


def _sizes_and_times(root: Path, paths: Iterable[str]) -> frozenset[tuple[str, int, int]]:
    return frozenset((path, *_size_and_time(root / path)) for path in paths)


def _size_and_time(file: Path) -> tuple[int, int]:
    try:
        found = file.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return -1, -1
    return (0, 0) if stat.S_ISDIR(found.st_mode) else (found.st_size, found.st_mtime_ns)


def _changed_untracked_files(
    root: Path, before: StateBeforeAgent, scope: Collection[str]
) -> list[str]:
    now = _sizes_and_times(root, (path for path, _size, _time in before.untracked))
    if changed := _unrequested((path for path, _size, _time in before.untracked - now), scope):
        logger.warning(
            "conflict_resolution: {} file(s) that git did not track before the round changed or "
            "were deleted since the round began: {}. Ralph Workflow keeps no version of such "
            "files, so they are left as they are; they are not part of the commit",
            len(changed),
            _first_names(changed),
        )
    return changed


def _tell_unstaged_files(before: StateBeforeAgent, paths: Collection[str]) -> None:
    if unstaged := sorted({*paths}.difference(_not_there(before, paths))):
        logger.warning(
            "conflict_resolution: {} are no longer staged; git did not track them before the round, "
            "so the files stay as they are and no version is kept",
            _first_names(unstaged),
        )


def _tell_files_no_longer_ignored(paths: list[str]) -> None:
    if paths:
        logger.warning(
            "conflict_resolution: git no longer ignores {}, because the ignore rules changed; they "
            "stay where they are and are not part of this commit, but a later one can contain them. "
            "To keep them out, add them to .gitignore or .git/info/exclude",
            paths,
        )


def _unrequested(paths: Iterable[str], scope: Collection[str]) -> list[str]:
    return sorted(path for path in paths if path not in scope and not is_ralph_workspace_path(path))


def _module(before: StateBeforeAgent, path: str) -> str:
    _, mode, commit, _ = before.index.get(path, ("- - - -",))[0].split(" ")
    return commit if mode == _MODULE else ""


def _write_index(root: Path, before: StateBeforeAgent, paths: list[str]) -> None:
    nothing = "0" * (
        64 if _git(root, "rev-parse", "--show-object-format").strip() == "sha256" else 40
    )
    lines = [f"0 {nothing}\t{path}" for path in paths]
    flagged: dict[str, list[str]] = {}
    for path in paths:
        for entry in before.index.get(path, ()):
            tag, rest = entry.split(" ", 1)
            lines.append(f"{rest}\t{path}")
            for flag in _FLAGS.get(tag, ()):
                flagged.setdefault(flag, []).append(path)
    _try(root, "update-index", "-z", "--index-info", text=_lines(lines))
    for flag, marked in flagged.items():
        _try(root, "update-index", flag, "-z", "--stdin", text=_lines(marked))


def _put_permissions_back(root: Path, before: StateBeforeAgent, scope: Collection[str]) -> None:
    now = _permissions(root, before.permissions)
    for path in _unrequested(now, scope):
        file = root / path
        differs = now[path] != before.permissions[path] and _permissions(root, (path,))
        if differs:
            file.chmod(before.permissions[path])


def _files(root: Path, paths: Iterable[str]) -> dict[str, tuple[str, str]]:
    found = dict.fromkeys(paths, _GONE)
    regular: dict[str, str] = {}
    for path in without_entries_behind_links(root, found):
        file = root / path
        try:
            mode = file.lstat().st_mode
        except (FileNotFoundError, NotADirectoryError):
            continue
        if stat.S_ISREG(mode):
            regular[path] = "100755" if mode & stat.S_IXUSR else "100644"
        elif stat.S_ISLNK(mode):
            target = str(file.readlink())
            found[path] = (_LINK, _git(root, "hash-object", "-w", "--stdin", text=target).strip())
        else:
            has_git = (file / ".git").exists()
            head = _try(file, "rev-parse", "HEAD", above=root) if has_git else None
            found[path] = ("directory", "") if head is None else (_MODULE, head.strip())
    stored = store_files(root, list(regular))
    return {**found, **{path: (mode, stored[path]) for path, mode in regular.items()}}


def _permissions(root: Path, paths: Iterable[str]) -> dict[str, int]:
    found: dict[str, int] = {}
    for path in without_entries_behind_links(root, paths):
        file = root / path
        try:
            mode = file.lstat().st_mode
        except (FileNotFoundError, NotADirectoryError):
            continue
        if stat.S_ISREG(mode):
            found[path] = stat.S_IMODE(mode)
    return found


def _ignored(root: Path) -> frozenset[str]:
    listed = _git(
        root, "ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z"
    )
    return frozenset(path.rstrip("/") for path in listed.split("\0") if path)


def _index(root: Path) -> dict[str, tuple[str, ...]]:
    found: dict[str, tuple[str, ...]] = {}
    for line in _git(root, "ls-files", "-s", "-v", "-z").split("\0"):
        entry, tab, path = line.partition("\t")
        if tab:
            found[path] = (*found.get(path, ()), entry)
    return found


def _status(root: Path) -> tuple[frozenset[str], frozenset[str]]:
    answer = _git(
        root, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=normal"
    )
    lines = [line for line in answer.split("\0") if line]
    return (
        frozenset(line[3:] for line in lines if line[1] not in " ?"),
        frozenset(line[3:].rstrip("/") for line in lines if line[1] == "?"),
    )


def _lines(names: Iterable[str]) -> str:
    return "".join(f"{name}\0" for name in names)


def _git(root: Path, *args: str, text: str | None = None) -> str:
    answer = _try(root, *args, text=text)
    if answer is None:
        raise RuntimeError(f"`git {args[0]}` gave no answer")
    return answer


def _try(root: Path, *args: str, text: str | None = None, above: Path | None = None) -> str | None:
    options = GitRunOptions(
        text=False,
        undecodable="surrogateescape",
        input_data=text,
        env=None if above is None else {"GIT_CEILING_DIRECTORIES": str(above.resolve())},
    )
    try:
        answer = run_git(args, cwd=root, label="git-state-before-agent", options=options)
    except GIT_CALL_FAILURES as exc:
        logger.warning("conflict_resolution: `git {}` failed: {}", args[0], exc)
        return None
    if answer.returncode != 0:
        logger.warning("conflict_resolution: `git {}` failed: {}", args[0], answer.stderr.strip())
        return None
    return answer.stdout
