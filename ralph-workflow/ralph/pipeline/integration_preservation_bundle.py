from __future__ import annotations

import hashlib
import os
import re
import shlex
import shutil
import stat
import tarfile
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from loguru import logger

from ralph.git._diff_options import (
    APPLICABLE_PATCH_ARGS,
    APPLY_PATCH_ARGS,
    EVERY_CHANGE_ARGS,
    EVERY_STATUS_ARGS,
)
from ralph.git._own_repository import folder_with_git, not_the_own_repository
from ralph.git.git_call_policy import GIT_FAILURES
from ralph.git.subprocess_runner import GitRunOptions, run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_bytes_if_changed, write_text_if_changed

__all__ = [
    "PRESERVATION_BUNDLE_RETENTION_SECONDS",
    "IntegrationPreservationBundle",
    "carry_preserved_commits",
    "mark_changes_as_taken_out",
    "name_changes_that_are_not_back",
    "preserve_integration_state",
    "prune_expired_preservation_bundles",
    "reapply_preserved_progress",
]

PRESERVATION_BUNDLE_RETENTION_SECONDS: Final[float] = 24 * 60 * 60
_NOT_BACK_RETENTION_SECONDS: Final[float] = 90 * 24 * 60 * 60
_BUNDLES: Final = "integration-preservation"
_WORK_DIFF: Final = "work.diff"
_NOT_SHOWN: Final = "files-git-does-not-show"
_ARCHIVE: Final = "worktree.tar"
_TAKEN_OUT: Final = "changes-taken-out"
_SHOWN_FILES: Final = 10
_NO_SUCH_REVISION: Final = 1
_NOT_COUNTED: Final = "-"
_NEW: Final = "?"
_SKIPPED: Final = "S"
_WILDCARD: Final = re.compile(r"[*?\[\\]")
_AS_IT_IS: Final = r"\\\g<0>"
_ID_KEYWORD: Final = re.compile(rb"\$Id:[^$\n]*\$")
_LINK: Final = "120000"
_SUBMODULE: Final = "160000"
_HASHED_AT_ONCE: Final = 500
_EXACT_NAMES: Final = GitRunOptions(text=False, undecodable="surrogateescape")


class _NoAnswerError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class IntegrationPreservationBundle:
    manifest_path: str
    backup_refs: tuple[str, ...]
    worktree_archive: str
    index_copy: str | None
    work_diff: str
    resolution_copy: str | None
    carried_commits: tuple[str, ...]
    carry_failures: tuple[str, ...]
    intent_record: str


@dataclass(frozen=True, slots=True)
class _SavedFile:
    content: str
    mode: str
    deleted: bool


def _answer(
    root: Path, args: tuple[str, ...], label: str, options: GitRunOptions | None = None
) -> str:
    try:
        result = run_git(args, cwd=root, label=label, options=options)
    except GIT_FAILURES as exc:
        raise _NoAnswerError(f"git {args[0]}: {exc}") from exc
    if result.returncode != 0:
        raise _NoAnswerError(f"git {args[0]}: {result.stderr.strip() or 'no reason given'}")
    return result.stdout


def _index_of(root: Path, label: str) -> Path:
    args = ("rev-parse", "--path-format=absolute", "--git-path", "index")
    return Path(_answer(root, args, label).removesuffix("\n"))


def _resolutions_of(root: Path, label: str) -> Path:
    git_dir = _answer(root, ("rev-parse", "--absolute-git-dir"), label)
    return Path(git_dir.removesuffix("\n")) / "rr-cache"


def _worktree_content(root: Path) -> tuple[tuple[str, ...], frozenset[str]]:
    touched = ("diff-index", *EVERY_STATUS_ARGS, "--no-renames", "--name-only", "--relative", "-z")
    listed = _answer(
        root,
        (*touched, "HEAD"),
        label="integration-preservation:list-content",
        options=_EXACT_NAMES,
    )
    tagged = _answer(
        root,
        ("ls-files", "-v", "-z", "--cached", "--others", "--exclude-standard"),
        label="integration-preservation:list-content",
        options=_EXACT_NAMES,
    )
    rows = tagged.split("\0")
    new = [row[2:] for row in rows if row[:1] == _NEW]
    flagged = [row[2:] for row in rows if row[:1] == _SKIPPED or row[:1].islower()]
    tracked = frozenset((*listed.split("\0"), *flagged))
    names: list[str] = []
    seen: set[str] = set()
    for name in (*sorted(tracked), *new):
        if not name or name in seen or name in {".git", ".agent"}:
            continue
        if name.startswith((".git/", ".agent/")):
            continue
        seen.add(name)
        names.append(name)
    return tuple(names), tracked.intersection(names)


def prune_expired_preservation_bundles(
    state_dir: Path, *, now: float | None = None
) -> tuple[Path, ...]:
    bundles_root = state_dir / _BUNDLES
    try:
        children = tuple(bundles_root.iterdir())
    except OSError:
        return ()
    current = time.time() if now is None else now
    removed: list[Path] = []
    for child in children:
        try:
            expired = child.is_dir() and _deleted_at(child) < current
        except OSError:
            continue
        if not expired:
            continue
        shutil.rmtree(child, ignore_errors=True)
        if not child.exists():
            removed.append(child)
    if removed:
        logger.info(
            "integration preservation: removed {} expired bundle(s) from {}",
            len(removed),
            bundles_root,
        )
    return tuple(removed)


def _deleted_at(folder: Path) -> float:
    taken_out = DEFAULT_FILE_BACKEND.exists(folder / _TAKEN_OUT)
    kept_for = _NOT_BACK_RETENTION_SECONDS if taken_out else PRESERVATION_BUNDLE_RETENTION_SECONDS
    return folder.stat().st_mtime + kept_for


def mark_changes_as_taken_out(bundle: IntegrationPreservationBundle) -> bool:
    diff_path = Path(bundle.work_diff)
    try:
        if DEFAULT_FILE_BACKEND.read_bytes(diff_path) != b"" or _not_shown_in(diff_path.parent):
            write_text_if_changed(DEFAULT_FILE_BACKEND, diff_path.with_name(_TAKEN_OUT), "")
    except OSError as exc:
        logger.error(
            "integration preservation: {} could not be marked as needed ({}), so nothing is reset",
            diff_path.parent,
            exc,
        )
        return False
    return True


def _changes_are_back(folder: Path) -> None:
    try:
        DEFAULT_FILE_BACKEND.unlink(folder / _TAKEN_OUT, missing_ok=True)
    except OSError as exc:
        logger.warning("integration preservation: {} stays marked as needed: {}", folder, exc)


def name_changes_that_are_not_back(root: Path, state_dir: Path) -> None:
    prune_expired_preservation_bundles(state_dir)
    try:
        folders = [
            path.parent
            for path in DEFAULT_FILE_BACKEND.glob(state_dir / _BUNDLES, f"*/{_TAKEN_OUT}")
        ]
        top = _top_folder(root) if folders else None
    except GIT_FAILURES as exc:
        logger.warning("The saved changes of {} could not be checked: {}", root, exc)
        return
    for folder in folders:
        if _all_are_back(root, top, folder):
            _changes_are_back(folder)
            continue
        logger.warning(
            "An integration took uncommitted changes out of {}, and it is not certain that all "
            "of them are back. {}. When you have them, delete {}",
            root,
            _where_the_changes_are(root, top, folder),
            folder,
        )


def _all_are_back(root: Path, top: Path | None, folder: Path) -> bool:
    try:
        return (
            top is not None
            and not _not_as_saved(top, _saved_files(top, folder / _WORK_DIFF))
            and not _other_than_the_copy(root, folder)
        )
    except GIT_FAILURES as exc:
        logger.warning("The saved changes in {} could not be compared: {}", folder, exc)
    except _NoAnswerError as exc:
        logger.warning("The saved changes in {} could not be compared: {}", folder, exc)
    return False


def _has_no_repository(root: Path) -> bool:
    if folder_with_git(root) is None:
        return True
    return not DEFAULT_FILE_BACKEND.exists(root / ".git") and _belongs_to_another_repository(root)


def _belongs_to_another_repository(root: Path) -> bool:
    unusable = (
        DEFAULT_FILE_BACKEND.exists(root / ".git") and folder_with_git(root) != root.resolve()
    )
    try:
        return unusable or bool(not_the_own_repository(root))
    except OSError as exc:
        logger.warning("Nobody can tell which repository {} belongs to: {}", root, exc)
        return True


def _back_up_tips(root: Path, token: str) -> tuple[str, ...]:
    tips: dict[str, str] = {}
    listed = _answer(
        root,
        ("for-each-ref", "--format=%(refname) %(objectname)", "refs/heads/"),
        label="integration-preservation:list-tips",
    )
    for row in listed.splitlines():
        ref, _, sha = row.partition(" ")
        tips[ref.removeprefix("refs/heads/").replace("/", "-")] = sha
    for name in ("HEAD", "ORIG_HEAD", "REBASE_HEAD", "MERGE_HEAD"):
        args = ("rev-parse", "--verify", "--quiet", name)
        tip = run_git(args, cwd=root, label="integration-preservation:read-operation-tip")
        if tip.returncode not in {0, _NO_SUCH_REVISION}:
            raise _NoAnswerError(f"git rev-parse {name}: {tip.stderr.strip()}")
        if tip.returncode == 0:
            tips[name.lower()] = tip.stdout.strip()
    backups = {f"refs/ralph-preserved/{token}/tips/{name}": sha for name, sha in tips.items()}
    for backup, sha in backups.items():
        _answer(root, ("update-ref", backup, sha), label="integration-preservation:backup-tip")
    return tuple(backups)


def _changed_lines(numstat: str) -> dict[str, tuple[int, int] | None]:
    changed: dict[str, tuple[int, int] | None] = {}
    for row in numstat.split("\0"):
        if row:
            added, removed, name = row.split("\t", 2)
            before = changed.get(name, (0, 0))
            if before is None or added == _NOT_COUNTED:
                changed[name] = None
            else:
                changed[name] = (before[0] + int(added), before[1] + int(removed))
    return changed


def _holds_all(saved: dict[str, tuple[int, int] | None], now: str) -> bool:
    expected = _changed_lines(now)
    return saved.keys() == expected.keys() and all(
        None in {lines, expected[name]} or lines == expected[name] for name, lines in saved.items()
    )


def _only(option: str, name: str) -> str:
    return f"--{option}={_WILDCARD.sub(_AS_IT_IS, name)}"


def _saved_files(top: Path, diff_path: Path) -> dict[str, _SavedFile]:
    if DEFAULT_FILE_BACKEND.read_bytes(diff_path) == b"":
        return {}
    args = ("apply", "--numstat", "-z", *APPLY_PATCH_ARGS, str(diff_path.resolve()))
    listed = _answer(top, args, "integration-preservation:list-work-diff", _EXACT_NAMES)
    names = [row.split("\t", 2)[2] for row in listed.split("\0") if row]
    headers = _headers(DEFAULT_FILE_BACKEND.read_bytes(diff_path))
    if len(names) != len(headers):
        raise _NoAnswerError(f"{diff_path} could not be read")
    return dict(zip(names, map(_saved_file, headers), strict=True))


def _headers(diff: bytes) -> list[list[str]]:
    headers: list[list[str]] = []
    in_header = False
    for line in diff.split(b"\n"):
        if line.startswith(b"diff --git "):
            headers.append([])
            in_header = True
        elif line.startswith((b"--- ", b"@@ ", b"GIT binary patch")):
            in_header = False
        elif in_header:
            headers[-1].append(line.decode("utf-8", "surrogateescape"))
    return headers


def _saved_file(header: list[str]) -> _SavedFile:
    content = mode = ""
    for line in header:
        if line.startswith("index "):
            ids, _, same_mode = line.removeprefix("index ").partition(" ")
            content = ids.partition("..")[2]
            mode = mode or same_mode
        elif line.startswith(("new mode ", "new file mode ", "deleted file mode ")):
            mode = line.rpartition(" ")[2]
    deleted = any(line.startswith("deleted file mode ") for line in header)
    return _SavedFile(content, mode, deleted)


def _not_as_saved(top: Path, files: dict[str, _SavedFile]) -> frozenset[str]:
    asked = ("config", "--type=bool", "--default=true", "--get", "core.fileMode")
    modes_count = _answer(top, asked, label="integration-preservation:file-mode").strip() == "true"
    differ: set[str] = set()
    to_hash: dict[str, str] = {}
    for name, saved in files.items():
        place = top / name
        found = _mode_of(place)
        if saved.deleted:
            same = found in {"", _SUBMODULE}
        elif saved.mode == _SUBMODULE:
            same = found == _SUBMODULE and _submodule_is_at(place, saved.content)
        elif _LINK in {saved.mode, found}:
            same = saved.mode == found and _link_hash(place) == saved.content
        else:
            same = found == saved.mode or (not modes_count and found not in {"", _SUBMODULE})
            if same and saved.content:
                to_hash[name] = saved.content
        if not same:
            differ.add(name)
    return frozenset(differ | _with_other_content(top, to_hash))


def _mode_of(place: Path) -> str:
    try:
        mode = place.lstat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return ""
    if stat.S_ISDIR(mode):
        return _SUBMODULE
    if stat.S_ISLNK(mode):
        return _LINK
    return "100755" if mode & stat.S_IXUSR else "100644"


def _submodule_is_at(place: Path, commit: str) -> bool:
    if not DEFAULT_FILE_BACKEND.exists(place / ".git"):
        return True
    at = _answer(place, ("rev-parse", "HEAD"), label="integration-preservation:submodule-commit")
    return at.strip() == commit


def _link_hash(place: Path) -> str:
    return _answer(
        place.parent,
        ("hash-object", "--stdin"),
        label="integration-preservation:hash-link",
        options=GitRunOptions(input_data=os.fsencode(place.readlink())),
    ).strip()


def _with_other_content(top: Path, expected: dict[str, str]) -> set[str]:
    converted = _hashes(top, list(expected))
    differ = [name for name, found in converted.items() if found != expected[name]]
    as_it_is = _hashes(top, differ, "--no-filters")
    return {name for name, found in as_it_is.items() if found != expected[name]}


def _hashes(top: Path, names: list[str], *how: str) -> dict[str, str]:
    hashes: list[str] = []
    for start in range(0, len(names), _HASHED_AT_ONCE):
        args = ("hash-object", *how, "--", *names[start : start + _HASHED_AT_ONCE])
        hashes += _answer(top, args, label="integration-preservation:hash-files").split()
    if len(hashes) != len(names):
        raise _NoAnswerError("git hash-object did not answer for every file")
    return dict(zip(names, hashes, strict=True))


def _is_in_place(top: Path, diff_path: Path) -> bool:
    return (
        run_git(
            ("apply", "--check", "--reverse", *APPLY_PATCH_ARGS, str(diff_path.resolve())),
            cwd=top,
            label="integration-preservation:is-in-place",
        ).returncode
        == 0
    )


def _save_work_diff(root: Path, diff_path: Path) -> frozenset[str]:
    top = _top_folder(root)
    if top is None:
        raise _NoAnswerError("git did not say to which repository the folder belongs")
    _answer(
        root,
        ("diff", *APPLICABLE_PATCH_ARGS, f"--output={diff_path.resolve()}", "HEAD"),
        label="integration-preservation:work-diff",
    )
    now = _answer(
        root,
        ("diff", *EVERY_CHANGE_ARGS, "--no-renames", "--numstat", "-z", "HEAD"),
        label="integration-preservation:changed-lines",
        options=_EXACT_NAMES,
    )
    saved = _saved_lines(top, diff_path)
    if not _holds_all(saved, now) or (saved and not _is_in_place(top, diff_path)):
        raise _NoAnswerError(f"{diff_path} does not hold all of them")
    here = root.resolve().relative_to(top.resolve()).as_posix()
    above = "" if here == "." else f"{here}/"
    return frozenset(name.removeprefix(above) for name in saved if name.startswith(above))


def _remember_what_git_does_not_show(
    root: Path, folder: Path, tracked: frozenset[str], shown: frozenset[str]
) -> None:
    names = [name for name in sorted(tracked - shown) if _is_a_file(root / name)]
    names = sorted(set(names) - _as_committed(root, names))
    if names:
        write_bytes_if_changed(
            DEFAULT_FILE_BACKEND, folder / _NOT_SHOWN, os.fsencode("\0".join(names))
        )


def _as_committed(root: Path, names: list[str]) -> set[str]:
    files = [name for name in names if not (root / name).is_symlink()]
    committed: dict[str, str] = {}
    for start in range(0, len(files), _HASHED_AT_ONCE):
        listed = _answer(
            root,
            ("ls-tree", "-z", "HEAD", "--", *files[start : start + _HASHED_AT_ONCE]),
            label="integration-preservation:list-committed",
            options=_EXACT_NAMES,
        )
        rows = (row.partition("\t") for row in listed.split("\0") if row)
        committed.update((name, described.split()[2]) for described, _, name in rows)
    found = _hashes(root, files, "--no-filters")
    return {name for name in files if committed.get(name) == found[name]}


def _is_a_file(place: Path) -> bool:
    return place.is_symlink() or place.is_file()


def _saved_lines(top: Path, diff_path: Path) -> dict[str, tuple[int, int] | None]:
    if DEFAULT_FILE_BACKEND.read_bytes(diff_path) == b"":
        return {}
    args = ("apply", "--numstat", "-z", *APPLY_PATCH_ARGS, str(diff_path.resolve()))
    return _changed_lines(
        _answer(top, args, "integration-preservation:list-work-diff", _EXACT_NAMES)
    )


def _carryable_commits(root: Path, target: str) -> tuple[tuple[str, ...], str, tuple[str, ...]]:
    added = f"{target}..HEAD"
    try:
        commits = _answer(
            root,
            ("rev-list", "--reverse", added),
            label="integration-preservation:carryable-commits",
        ).split()
        intent = _answer(
            root, ("log", "--format=%H%n%B%n---", added), label="integration-preservation:intent"
        )
    except _NoAnswerError as exc:
        return (), "", (f"commit range could not be read ({exc})",)
    return tuple(commits), intent, ()


def preserve_integration_state(
    root: Path,
    *,
    state_dir: Path,
    target: str,
) -> IntegrationPreservationBundle | None:
    prune_expired_preservation_bundles(state_dir)
    token_source = f"{root.resolve()}:{time.time_ns()}".encode()
    token = hashlib.sha256(token_source).hexdigest()[:16]
    bundle_dir = state_dir / _BUNDLES / token
    archive_path = bundle_dir / _ARCHIVE
    diff_path = bundle_dir / _WORK_DIFF
    names: tuple[str, ...] = ()
    backup_refs: tuple[str, ...] = ()
    commits: tuple[str, ...] = ()
    intent = ""
    carry_failures: tuple[str, ...] = ()
    copied_index: str | None = None
    resolution_copy: str | None = None
    try:
        bundle_dir.mkdir(parents=True, exist_ok=False)
        if _has_no_repository(root):
            logger.warning(
                "integration preservation: {} has no .git, so nobody can tell whether it holds "
                "uncommitted changes; none are saved",
                root,
            )
            diff_path.write_text("", encoding="utf-8")
        else:
            backup_refs = _back_up_tips(root, token)
            names, tracked = _worktree_content(root)
            index_source = _index_of(root, label="integration-preservation:index-path")
            if index_source.is_file():
                copied_index = str(shutil.copy2(index_source, bundle_dir / "index"))
            shown = _save_work_diff(root, diff_path)
            _remember_what_git_does_not_show(root, bundle_dir, tracked, shown)
            rr_cache = _resolutions_of(root, label="integration-preservation:git-dir")
            if rr_cache.is_dir():
                resolution_copy = str(
                    shutil.copytree(rr_cache, bundle_dir / "recorded-resolutions")
                )
            commits, intent, carry_failures = _carryable_commits(root, target)
        with tarfile.open(archive_path, "w") as archive:
            for relative in names:
                path = root / relative
                if path.is_file() or path.is_symlink():
                    archive.add(path, arcname=relative, recursive=False)
        intent_path = bundle_dir / "intent.txt"
        intent_path.write_text(intent, encoding="utf-8")
        manifest_path = bundle_dir / "manifest.json"
        bundle = IntegrationPreservationBundle(
            manifest_path=str(manifest_path),
            backup_refs=backup_refs,
            worktree_archive=str(archive_path),
            index_copy=copied_index,
            work_diff=str(diff_path),
            resolution_copy=resolution_copy,
            carried_commits=commits,
            carry_failures=carry_failures,
            intent_record=str(intent_path),
        )
        manifest_path.write_text(
            "\n".join(
                (
                    f"worktree_archive={bundle.worktree_archive}",
                    f"index_copy={bundle.index_copy or ''}",
                    f"work_diff={bundle.work_diff}",
                    f"resolution_copy={bundle.resolution_copy or ''}",
                    f"intent_record={bundle.intent_record}",
                    *(f"backup_ref={ref}" for ref in bundle.backup_refs),
                    *(f"carryable_commit={commit}" for commit in bundle.carried_commits),
                    *(f"not_carried={failure}" for failure in bundle.carry_failures),
                )
            )
            + "\n",
            encoding="utf-8",
        )
        return bundle
    except (OSError, tarfile.TarError, _NoAnswerError) as exc:
        logger.error(
            "integration preservation: the uncommitted changes of {} could not be saved ({}), so "
            "nothing is reset",
            root,
            exc,
        )
        return None


def carry_preserved_commits(
    root: Path,
    bundle: IntegrationPreservationBundle,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    carried: list[str] = []
    failures: list[str] = list(bundle.carry_failures)
    for commit in bundle.carried_commits:
        result = run_git(
            ("-c", "core.hooksPath=/dev/null", "cherry-pick", commit),
            cwd=root,
            label="integration-preservation:carry-commit",
        )
        if result.returncode == 0:
            carried.append(commit)
            continue
        run_git(
            ("-c", "core.hooksPath=/dev/null", "cherry-pick", "--abort"),
            cwd=root,
            label="integration-preservation:abort-carry",
        )
        failures.append(f"{commit}: did not replay cleanly")
    return tuple(carried), tuple(failures)


def _top_folder(root: Path) -> Path | None:
    try:
        top = run_git(
            ("rev-parse", "--show-toplevel"), cwd=root, label="integration-preservation:top-folder"
        )
    except GIT_FAILURES:
        return None
    if top.returncode != 0 or _belongs_to_another_repository(root):
        return None
    return Path(top.stdout.removesuffix("\n"))


def _archived_names(archive_path: Path) -> frozenset[str]:
    try:
        with tarfile.open(name=archive_path, mode="r") as archive:
            return frozenset(archive.getnames())
    except (OSError, tarfile.TarError):
        return frozenset()


def _not_shown_in(folder: Path) -> tuple[str, ...]:
    if not DEFAULT_FILE_BACKEND.exists(folder / _NOT_SHOWN):
        return ()
    return tuple(os.fsdecode(DEFAULT_FILE_BACKEND.read_bytes(folder / _NOT_SHOWN)).split("\0"))


def _other_than_the_copy(root: Path, folder: Path) -> tuple[str, ...]:
    names = _not_shown_in(folder)
    if not names:
        return ()
    try:
        with tarfile.open(name=folder / _ARCHIVE, mode="r") as archive:
            return tuple(name for name in names if not _is_the_copy(archive, name, root / name))
    except (OSError, KeyError, tarfile.TarError) as exc:
        raise _NoAnswerError(f"the copies in {folder / _ARCHIVE} could not be read: {exc}") from exc


def _is_the_copy(archive: tarfile.TarFile, name: str, place: Path) -> bool:
    member = archive.getmember(name)
    if member.issym() or place.is_symlink():
        return member.issym() and place.is_symlink() and str(place.readlink()) == member.linkname
    saved = archive.extractfile(member)
    if saved is None or not place.is_file():
        return False
    return _as_git_may_write_it(saved.read()) == _as_git_may_write_it(place.read_bytes())


def _as_git_may_write_it(content: bytes) -> bytes:
    return _ID_KEYWORD.sub(b"$Id$", content.replace(b"\r\n", b"\n"))


def _where_the_changes_are(root: Path, top: Path | None, folder: Path) -> str:
    command = shlex.join(("git", "apply", *APPLY_PATCH_ARGS, str(folder / _WORK_DIFF)))
    one_file = shlex.join(("tar", "-xf", str(folder / _ARCHIVE), "-C", str(root)))
    deleted_on = datetime.fromtimestamp(_deleted_at(folder), UTC).date().isoformat()
    return (
        f"The changes are in {folder / _WORK_DIFF}; to put them back, run in "
        f"{top or 'the top folder of the repository'}: {command}. If they do not fit, {one_file} "
        f"<file>, with the name in quotes, overwrites one file with its complete copy. {_which_files(root, top, folder)} "
        f"{_which_are_not_shown(root, folder)}Both are deleted on {deleted_on}"
    )


def _shown(names: list[str]) -> str:
    joined = ", ".join(names[:_SHOWN_FILES]) or "none"
    return os.fsencode(joined).decode("utf-8", "replace")


def _which_are_not_shown(root: Path, folder: Path) -> str:
    try:
        names = _other_than_the_copy(root, folder)
    except _NoAnswerError as exc:
        return f"Changes that git does not show could not be checked ({exc}). "
    if not names:
        return ""
    return (
        f"Git does not show changes in these files, so only {folder / _ARCHIVE} has them, and they "
        f"are not put back by themselves ({len(names)}): {_shown(list(names))}. "
    )


def _which_files(root: Path, top: Path | None, folder: Path) -> str:
    if top is None:
        return "Which files they concern is not known."
    try:
        changed = _saved_files(top, folder / _WORK_DIFF)
    except (OSError, _NoAnswerError) as exc:
        return f"Which files they concern could not be listed ({exc})."
    here = root.resolve().relative_to(top.resolve()).as_posix()
    archived = {
        name if here == "." else f"{here}/{name}": name
        for name in _archived_names(folder / _ARCHIVE)
    }
    complete = [archived[name] for name in changed if name in archived]
    without = [name for name in changed if name not in archived]
    return (
        f"Complete copies in {folder / _ARCHIVE} ({len(complete)}): "
        f"{_shown(complete)}. Not in it, for example because they were "
        f"deleted ({len(without)}): {_shown(without)}."
    )


def _put_back(top: Path | None, diff_path: Path) -> bool:
    if top is None:
        raise _NoAnswerError("git did not say to which repository the folder belongs")
    files = _saved_files(top, diff_path)
    missing = _not_as_saved(top, files)
    if missing:
        there = [_only("exclude", name) for name in files if name not in missing]
        _answer(
            top,
            ("apply", *there, *APPLY_PATCH_ARGS, str(diff_path.resolve())),
            label="integration-preservation:reapply-work-diff",
        )
    return not missing or not _not_as_saved(top, files)


def _reapply_work_diff(root: Path, bundle: IntegrationPreservationBundle) -> bool:
    diff_path = Path(bundle.work_diff)
    top = _top_folder(root)
    try:
        if DEFAULT_FILE_BACKEND.read_bytes(diff_path) == b"" and not _not_shown_in(
            diff_path.parent
        ):
            return True
        back = _put_back(top, diff_path)
        if back and not _other_than_the_copy(root, diff_path.parent):
            _changes_are_back(diff_path.parent)
            return True
        reason = (
            "git does not show some of them"
            if back
            else "it is not certain that all of them are back"
        )
    except _NoAnswerError as exc:
        reason = str(exc)
    except GIT_FAILURES as exc:
        reason = str(exc)
    logger.error(
        "integration preservation: uncommitted changes are missing from {}, or nobody can confirm "
        "that they are back ({}). {}",
        root,
        reason,
        _where_the_changes_are(root, top, diff_path.parent),
    )
    return False


def reapply_preserved_progress(
    root: Path,
    bundle: IntegrationPreservationBundle,
) -> bool:
    if bundle.index_copy is not None:
        try:
            shutil.copy2(
                bundle.index_copy,
                _index_of(root, label="integration-preservation:reapply-index-path"),
            )
        except (OSError, _NoAnswerError) as exc:
            logger.error(
                "integration preservation: what was staged in {} could not be put back ({}). It is "
                "saved in {}",
                root,
                exc,
                bundle.index_copy,
            )
    changes_back = _reapply_work_diff(root, bundle)
    if bundle.resolution_copy is not None:
        try:
            destination = _resolutions_of(root, label="integration-preservation:reapply-git-dir")
            if destination.exists():
                shutil.rmtree(destination)
            shutil.copytree(bundle.resolution_copy, destination)
        except (OSError, _NoAnswerError) as exc:
            logger.error(
                "integration preservation: the recorded conflict resolutions could not be put back "
                "in {} ({}). They are saved in {}",
                root,
                exc,
                bundle.resolution_copy,
            )
    return changes_back
