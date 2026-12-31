from __future__ import annotations

import hashlib
import json
import stat
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final

from git import GitError
from loguru import logger

from ralph.checked_accessors import as_mapping, as_str_list, loads_json
from ralph.git._held_back_state import worktree_git_dir
from ralph.git.ignored_local_files import save_ignored_files
from ralph.git.subprocess_runner import GitRunOptions, run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import atomic_write_text_if_changed
from ralph.process.manager import SubprocessError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

__all__ = [
    "INDEX_IN_USE",
    "LocalCopies",
    "count_changed_files",
    "find_local_copies",
    "settle_matched_copies",
    "stage_matched_copies",
]

INDEX_IN_USE: Final = "another git command is using it"

_JOURNAL: Final = "ralph-catchup-index.json"
_LOCK: Final = "index.lock"
_ABSENT: Final = ""
_OTHER: Final = "other"
_LINK_MODE: Final = "120000"
_FILE_MODES: Final = ("100644", "100755")
_SHA1_HEX_LENGTH: Final = 40
_PLAIN_TAG: Final = "H"
_INTENT_TO_ADD: Final = "A"
_FAILURES: Final = (
    SubprocessError,
    GitError,
    OSError,
    RuntimeError,
    ValueError,
    KeyError,
)

type _Entries = dict[str, str]


@dataclass(frozen=True)
class LocalCopies:
    edited: tuple[str, ...] = ()
    staged: Mapping[str, str] | None = None
    incoming: Mapping[str, str] | None = None
    unsaved: str = ""


def _answer(
    root: Path, args: tuple[str, ...], step: str, *, given: Sequence[str] | None = None
) -> list[str] | None:
    data = None if given is None else "".join(given).encode()
    options = GitRunOptions(text=False, input_data=data)
    try:
        result = run_git(args, cwd=root, label=f"catchup-{step}", options=options)
    except _FAILURES:
        return None
    return result.stdout.split("\0") if result.returncode == 0 else None


def _incoming_changes(
    root: Path, current_sha: str, target_sha: str
) -> tuple[_Entries, _Entries] | None:
    fields = _answer(
        root,
        ("diff-tree", "-r", "-z", "--no-renames", "--no-abbrev", current_sha, target_sha),
        "incoming-paths",
    )
    if fields is None:
        return None
    before: _Entries = {}
    after: _Entries = {}
    for change, path in zip(fields[::2], fields[1::2], strict=False):
        old_mode, new_mode, old_blob, new_blob, status = change.removeprefix(":").split(" ")
        before[path] = _ABSENT if status == "A" else f"{old_mode} {old_blob}"
        after[path] = _ABSENT if status == "D" else f"{new_mode} {new_blob}"
    return before, after


def count_changed_files(root: Path, old: str, new: str) -> int | None:
    names = _answer(root, ("diff", "--name-only", "-z", old, new), "changed-files")
    return None if names is None else len(names) - 1


def _staged_paths(root: Path) -> frozenset[str] | None:
    names = _answer(
        root,
        ("diff", "--cached", "--name-only", "--no-renames", "-z"),
        "staged-paths",
    )
    return None if names is None else frozenset(names)


def _local_edits(root: Path) -> tuple[frozenset[str], frozenset[str]] | None:
    unstaged = _answer(root, ("diff", "--name-status", "--no-renames", "-z"), "unstaged-paths")
    staged = _staged_paths(root)
    untracked = _answer(
        root, ("ls-files", "--others", "--exclude-standard", "-z"), "untracked-paths"
    )
    if unstaged is None or staged is None or untracked is None:
        return None
    changes = tuple(zip(unstaged[::2], unstaged[1::2], strict=False))
    promised = frozenset(path for status, path in changes if status == _INTENT_TO_ADD)
    return frozenset(path for _, path in changes) | staged | frozenset(untracked), promised


def _index_entries(root: Path) -> _Entries | None:
    listed = _answer(root, ("ls-files", "-s", "-v", "-z"), "index-entries")
    if listed is None:
        return None
    entries: _Entries = {}
    for line in filter(None, listed):
        facts, _, path = line.partition("\t")
        tag, mode, blob, stage = facts.split(" ")
        plain = tag == _PLAIN_TAG and stage == "0"
        entries[path] = f"{mode} {blob}" if plain else _OTHER
    return entries


def _link_entry(target: Path, blob_length: int) -> str:
    text = str(target.readlink()).encode(errors="surrogateescape")
    algorithm = "sha1" if blob_length == _SHA1_HEX_LENGTH else "sha256"
    digest = hashlib.new(algorithm, b"blob %d\0" % len(text) + text, usedforsecurity=False)
    return f"{_LINK_MODE} {digest.hexdigest()}"


def _worktree_entries(root: Path, incoming: Mapping[str, str]) -> _Entries | None:
    entries: _Entries = {}
    files: list[tuple[str, str]] = []
    for path, wanted in incoming.items():
        try:
            mode = (root / path).lstat().st_mode
            if stat.S_ISLNK(mode):
                entries[path] = _link_entry(root / path, len(wanted.partition(" ")[2]))
            elif stat.S_ISREG(mode) and "\n" not in path and not path.startswith('"'):
                files.append((path, _FILE_MODES[bool(mode & stat.S_IXUSR)]))
            else:
                entries[path] = _OTHER
        except (FileNotFoundError, NotADirectoryError):
            entries[path] = _ABSENT
        except OSError:
            return None
    if not files:
        return entries
    hashed = _answer(
        root,
        ("hash-object", "--stdin-paths"),
        "hash-object",
        given=[f"{path}\n" for path, _ in files],
    )
    blobs = [] if hashed is None else hashed[0].split()
    if len(blobs) != len(files):
        return None
    entries.update(
        {path: f"{mode} {blob}" for (path, mode), blob in zip(files, blobs, strict=True)}
    )
    return entries


def _ignores_file_mode(root: Path) -> bool | None:
    told = _answer(
        root,
        ("config", "--type=bool", "--default", "true", "--get", "core.fileMode"),
        "file-mode",
    )
    return None if told is None else told[0].strip() == "false"


def _differs_in_mode_only(found: str, wanted: str) -> bool:
    found_mode, _, found_blob = found.partition(" ")
    wanted_mode, _, wanted_blob = wanted.partition(" ")
    return found_blob == wanted_blob and {found_mode, wanted_mode} == set(_FILE_MODES)


def _edited_paths(root: Path, incoming: Mapping[str, str]) -> tuple[str, ...] | None:
    found = _worktree_entries(root, incoming)
    if found is None:
        return None
    edited = tuple(path for path, wanted in incoming.items() if found[path] != wanted)
    if not edited or not all(_differs_in_mode_only(found[p], incoming[p]) for p in edited):
        return edited
    ignored = _ignores_file_mode(root)
    if ignored is None:
        return None
    return () if ignored else edited


def find_local_copies(root: Path, current_sha: str, target_sha: str) -> LocalCopies | None:
    copies = _matched_copies(root, current_sha, target_sha)
    if copies is None or copies.edited:
        return copies
    return replace(copies, unsaved=save_ignored_files(root, target_sha))


def _matched_copies(root: Path, current_sha: str, target_sha: str) -> LocalCopies | None:
    changes = _incoming_changes(root, current_sha, target_sha)
    edits = _local_edits(root)
    if changes is None or edits is None:
        return None
    before, after = changes
    touched, promised = edits
    overlap = sorted(touched & after.keys())
    if not overlap:
        return LocalCopies()
    index = _index_entries(root)
    if index is None:
        return None
    staged = {path: index.get(path, _ABSENT) for path in overlap}
    foreign = tuple(
        path
        for path in overlap
        if path in promised or staged[path] not in {before[path], after[path]}
    )
    if foreign:
        return LocalCopies(edited=foreign)
    incoming = {path: after[path] for path in overlap}
    edited = _edited_paths(root, incoming)
    return None if edited is None else LocalCopies(edited, staged, incoming)


def _write_index(root: Path, changes: Mapping[str, tuple[str, str]]) -> str:
    lines = [
        f"{new or '0 ' + '0' * len(old.partition(' ')[2])}\t{path}\0"
        for path, (old, new) in changes.items()
    ]
    options = GitRunOptions(text=False, input_data="".join(lines).encode())
    try:
        result = run_git(
            ("update-index", "-z", "--index-info"),
            cwd=root,
            label="catchup-set-index",
            options=options,
        )
    except _FAILURES as exc:
        return f"{type(exc).__name__}: {exc}"
    if result.returncode == 0:
        return ""
    said = " ".join(result.stderr.split())
    taken = _LOCK in said and "File exists" in said
    return INDEX_IN_USE if taken else said or f"git update-index ended with {result.returncode}"


def _journal_of(root: Path) -> Path | None:
    git_dir = worktree_git_dir(root)
    return None if git_dir is None else git_dir / _JOURNAL


def _read_journal(journal: Path) -> dict[str, tuple[str, str]]:
    raw = as_mapping(loads_json(DEFAULT_FILE_BACKEND.read_text(journal)), field="catch-up record")
    changes: dict[str, tuple[str, str]] = {}
    for path, entries in raw.items():
        before, taken = as_str_list(entries, field=path)
        changes[path] = (before, taken)
    return changes


def stage_matched_copies(root: Path, copies: LocalCopies) -> str:
    if copies.staged is None or copies.incoming is None:
        return ""
    changes = {
        path: (before, copies.incoming[path])
        for path, before in copies.staged.items()
        if before != copies.incoming[path]
    }
    if not changes:
        return ""
    journal = _journal_of(root)
    index = _index_entries(root)
    if journal is None or index is None:
        return "git did not say what is staged"
    if any(
        index.get(path, _ABSENT) != before for path, (before, _) in changes.items()
    ) or DEFAULT_FILE_BACKEND.exists(journal.with_name(_LOCK)):
        return INDEX_IN_USE
    try:
        atomic_write_text_if_changed(
            DEFAULT_FILE_BACKEND,
            journal,
            json.dumps(changes),
            tmp_path=journal.with_suffix(".tmp"),
        )
    except OSError as exc:
        return f"cannot write {journal}: {exc}"
    return _write_index(root, changes)


def settle_matched_copies(root: Path) -> bool:
    journal = _journal_of(root)
    if journal is None or not DEFAULT_FILE_BACKEND.exists(journal):
        return True
    try:
        changes = _read_journal(journal)
    except OSError:
        return False
    except (ValueError, TypeError) as exc:
        logger.warning("auto_integrate catch-up: dropped the unreadable {}: {}", journal, exc)
        changes = {}
    if changes:
        staged = _staged_paths(root)
        index = _index_entries(root)
        if staged is None or index is None:
            return False
        returned = {
            path: (taken, before)
            for path, (before, taken) in changes.items()
            if path in staged and index.get(path, _ABSENT) == taken
        }
        if returned and _write_index(root, returned):
            return False
    try:
        DEFAULT_FILE_BACKEND.unlink(journal, missing_ok=True)
    except OSError:
        return False
    return True
