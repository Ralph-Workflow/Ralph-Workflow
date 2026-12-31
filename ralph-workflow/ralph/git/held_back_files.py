from __future__ import annotations

import os
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from typing import TYPE_CHECKING, Final
from urllib.parse import quote, unquote

from git import Repo
from loguru import logger

from ralph.git._held_back_state import (
    HeldBack,
    decode_held_back,
    earlier_lines_are_missing,
    encode_held_back,
    holding_patterns,
    holding_patterns_in,
    lines_around_holding_patterns,
    read_held_back,
    read_sparse_file,
    sparse_file_is_released,
    sparse_file_of,
    sparse_text_after_release,
    state_file_of,
    worktree_git_dir,
)
from ralph.git.agent_state import AGENT_STATE_DIR, has_unfinished_operation, is_there
from ralph.git.git_call_policy import GIT_FAILURES
from ralph.git.git_command_queue import route_git_method
from ralph.git.merge import observe_unmerged_paths
from ralph.git.subprocess_runner import GitRunOptions, run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import atomic_write_bytes_if_changed
from ralph.phases._agent_internal_paths import (
    WRITE_STAGING_NAME,
    is_log_or_checkpoint_of_ralph,
    is_log_or_state_of_ralph,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator
    from pathlib import Path

__all__ = ["SAVED_AGENT_FILES_REF", "holding_back_agent_files"]

SAVED_AGENT_FILES_REF: Final[str] = "refs/worktree/ralph-agent-files"
_FROM_STDIN: Final[tuple[str, ...]] = ("--pathspec-from-file=-", "--pathspec-file-nul")
_RECORD: Final[str] = "held-back.json"
_SYMLINK_MODE: Final[str] = "120000"
_EXECUTABLE_MODE: Final[str] = "100755"
_held_roots: ContextVar[frozenset[Path]] = ContextVar("held_roots", default=frozenset())


@contextmanager
def holding_back_agent_files(root: Path) -> Iterator[None]:
    roots = _held_roots.get()
    if root in roots:
        yield
        return
    token = _held_roots.set(roots | {root})
    ready = False
    try:
        ready = _guarded(root, _release)
        if ready:
            _guarded(root, _hold_back)
        yield
    finally:
        try:
            if ready:
                _guarded(root, _release)
        finally:
            _held_roots.reset(token)


def _guarded(root: Path, step: Callable[[Path], None]) -> bool:
    try:
        step(root)
    except GIT_FAILURES as exc:
        logger.warning("Could not hold back changed agent files in {}: {}", root, exc)
        return False
    return True


def _git(
    root: Path, *args: str, names: Iterable[str] | None = None, text: str | None = None
) -> str:
    result = run_git(
        ("--literal-pathspecs", *args),
        cwd=root,
        label=f"held-back:{args[0]}",
        options=GitRunOptions(
            check=True,
            input_data=text if names is None else "".join(f"{name}\0" for name in names),
        ),
    )
    return result.stdout


def _names(listing: str) -> list[str]:
    return [name for name in listing.split("\0") if name]


def _is_unfinished(root: Path) -> bool:
    git_dir = worktree_git_dir(root)
    return git_dir is not None and has_unfinished_operation(git_dir)


def _hold_back(root: Path) -> None:
    if not (root / ".git").exists():
        return
    unfinished = _is_unfinished(root)
    held = read_held_back(root)
    changed = _changed_agent_files(root, unfinished=unfinished)
    if not changed or _uses_sparse_checkout(root):
        return
    before = read_sparse_file(root)
    above, below = "", ""
    target = sparse_file_of(root)
    if held is not None and target is not None and not sparse_file_is_released(before, held):
        around = None if before is None else lines_around_holding_patterns(before, held.paths)
        if around is None:
            _keep_unclear_lines(target, before, held)
        else:
            above, below = around
            before = held.sparse_before
    state = HeldBack(tuple(sorted({*(held.paths if held else ()), *changed})), before)
    _write_whole(state_file_of(root), encode_held_back(state))
    _save(root, state, keep=held is not None)
    _write_whole(target, f"{above}{holding_patterns(state.paths)}{below}")
    if not unfinished:
        _git(root, "reset", "--quiet", "HEAD", *_FROM_STDIN, names=state.paths)
    _mark(root, "--skip-worktree", changed)
    logger.info(
        "Integration leaves these changed agent files as they are on disk: {}",
        ", ".join(state.paths),
    )


def _changed_agent_files(root: Path, *, unfinished: bool) -> list[str]:
    base = () if unfinished else ("HEAD",)
    listing = _git(root, "diff", "--name-only", "--no-renames", "-z", *base, "--", AGENT_STATE_DIR)
    left = _logs_leaving_the_project(root)
    changed = [name for name in sorted({*_names(listing)} - left) if "\n" not in name]
    if not changed or not unfinished:
        return changed
    conflicts = observe_unmerged_paths(root)
    if not conflicts.query_ok:
        raise RuntimeError("the conflicted files of an unfinished operation could not be read")
    return [name for name in changed if name not in conflicts.paths]


def _logs_leaving_the_project(root: Path) -> frozenset[str]:
    listing = _git(
        root,
        "diff",
        "--cached",
        "--name-only",
        "--no-renames",
        "--diff-filter=D",
        "-z",
        "HEAD",
        "--",
        AGENT_STATE_DIR,
    )
    return frozenset(name for name in _names(listing) if is_log_or_checkpoint_of_ralph(name))


def _uses_sparse_checkout(root: Path) -> bool:
    setting = _git(root, "config", "--type=bool", "--default=false", "core.sparseCheckout")
    return setting.strip() == "true"


def _mark(root: Path, flag: str, paths: Iterable[str]) -> None:
    tracked = _names(_git(root, "ls-files", "-z", "--", *paths))
    if tracked:
        _git(root, "update-index", flag, "-z", "--stdin", names=tracked)


def _write_whole(target: Path | None, text: str) -> None:
    if target is None:
        raise RuntimeError("the git directory of this worktree was not found")
    DEFAULT_FILE_BACKEND.mkdir(target.parent, parents=True, exist_ok=True)
    atomic_write_bytes_if_changed(
        DEFAULT_FILE_BACKEND,
        target,
        text.encode("utf-8", errors="surrogateescape"),
        tmp_path=target.with_name(f"{target.name}.ralph"),
    )


def _save(root: Path, state: HeldBack, *, keep: bool) -> None:
    entries = _saved(root) if keep else {}
    files: list[str] = []
    for path in state.paths:
        file = root / path
        if file.is_symlink():
            blob = _git(root, "hash-object", "-w", "--stdin", text=str(file.readlink()))
            entries[path] = (_SYMLINK_MODE, blob.strip())
        elif file.is_file():
            files.append(path)
    if files:
        blobs = _git(root, "hash-object", "-w", "--no-filters", "--", *files).split()
        for path, blob in zip(files, blobs, strict=True):
            mode = _EXECUTABLE_MODE if os.access(root / path, os.X_OK) else "100644"
            entries[path] = (mode, blob)
    record = _git(root, "hash-object", "-w", "--stdin", text=encode_held_back(state)).strip()
    lines = [
        f"100644 blob {record}\t{_RECORD}",
        *(f"{mode} blob {blob}\t{quote(path, safe='')}" for path, (mode, blob) in entries.items()),
    ]
    tree = _git(root, "mktree", "-z", names=lines).strip()
    _git(root, "update-ref", SAVED_AGENT_FILES_REF, tree)


def _saved(root: Path) -> dict[str, tuple[str, str]]:
    listing = run_git(
        ("ls-tree", "-z", SAVED_AGENT_FILES_REF), cwd=root, label="held-back:saved-files"
    )
    entries: dict[str, tuple[str, str]] = {}
    for entry in _names(listing.stdout if listing.returncode == 0 else ""):
        details, _, name = entry.partition("\t")
        mode, _, blob = details.split(" ")
        if name != _RECORD:
            entries[unquote(name)] = (mode, blob)
    return entries


def _held_state(root: Path) -> HeldBack | None:
    file = state_file_of(root)
    if file is None:
        return None
    try:
        state = read_held_back(root)
        problem = "is missing"
    except ValueError as exc:
        state = None
        problem = f"cannot be read ({exc})"
    if state is not None:
        return state
    if _git(root, "for-each-ref", "--format=%(refname)", SAVED_AGENT_FILES_REF).strip():
        copy = _git(root, "cat-file", "blob", f"{SAVED_AGENT_FILES_REF}:{_RECORD}")
        state = decode_held_back(copy)
        logger.warning(
            "The list of agent files that Ralph Workflow holds back {}: {}. "
            "Its copy in {} is used instead, so nothing is lost.",
            problem,
            file,
            SAVED_AGENT_FILES_REF,
        )
        _write_whole(file, encode_held_back(state))
        return state
    if DEFAULT_FILE_BACKEND.exists(file):
        _drop_unreadable_state(root, file, problem)
    return None


def _drop_unreadable_state(root: Path, file: Path, problem: str) -> None:
    listing = _names(_git(root, "ls-files", "-v", "-z", "--", AGENT_STATE_DIR))
    hidden = [entry[2:] for entry in listing if entry.startswith("S ")]
    if hidden:
        raise RuntimeError(
            f"the list of held back files {problem}: {file}, and it has no copy. These agent "
            f"files are unchanged on disk, but git does not show their changes: "
            f"{', '.join(hidden)}. To release them, run `git update-index --no-skip-worktree` "
            f"for each of them, check {sparse_file_of(root)}, and delete {file}"
        )
    logger.warning(
        "The list of agent files that Ralph Workflow holds back {}: {}. "
        "No file is held back, so the list is removed.",
        problem,
        file,
    )
    DEFAULT_FILE_BACKEND.unlink(file, missing_ok=True)


def _release(root: Path) -> None:
    state = _held_state(root) if (root / ".git").exists() else None
    if state is None or _is_unfinished(root):
        return
    _bring_back_removed_files(root, state.paths)
    _mark(root, "--no-skip-worktree", state.paths)
    _release_sparse_file(root, state)
    _git(root, "update-ref", "-d", SAVED_AGENT_FILES_REF)
    if (file := state_file_of(root)) is not None:
        DEFAULT_FILE_BACKEND.unlink(file, missing_ok=True)


def _release_sparse_file(root: Path, state: HeldBack) -> None:
    current = read_sparse_file(root)
    target = sparse_file_of(root)
    if target is None or sparse_file_is_released(current, state):
        return
    around = None if current is None else lines_around_holding_patterns(current, state.paths)
    if around is None:
        _keep_unclear_lines(target, current, state)
        return
    released = sparse_text_after_release(around, state.sparse_before)
    _write_whole(state_file_of(root), encode_held_back(replace(state, sparse_released=released)))
    if released is None:
        DEFAULT_FILE_BACKEND.unlink(target, missing_ok=True)
    else:
        _write_whole(target, released)


def _keep_unclear_lines(target: Path, current: str | None, state: HeldBack) -> None:
    own = holding_patterns_in(current or "", state.paths)
    notes: list[str] = []
    if own:
        notes.append(f"These lines may come from Ralph Workflow: {', '.join(own)}.")
    if state.sparse_before and earlier_lines_are_missing(current, state.sparse_before):
        saved = target.with_name(f"{target.name}.before-ralph")
        _write_whole(saved, state.sparse_before)
        notes.append(f"What the file contained before is saved in {saved}.")
    if notes:
        logger.warning(
            "{} was changed while Ralph Workflow held back agent files, and the lines that "
            "Ralph Workflow had written there can no longer be found clearly. "
            "The file stays as it is. {}",
            target,
            " ".join(notes),
        )


def _bring_back_removed_files(root: Path, held: Iterable[str]) -> None:
    saved = _saved(root)
    gone = [
        path
        for path in held
        if path in saved and not is_there(root / path) and not is_log_or_state_of_ralph(path)
    ]
    if not gone:
        return
    repo = Repo(root)
    try:
        for path in gone:
            mode, blob = saved[path]
            content = route_git_method(
                repo,
                "cat_file",
                ("blob", blob),
                {"stdout_as_string": False, "strip_newline_in_stdout": False},
            )
            _write_back(
                root / path, mode, content if isinstance(content, bytes) else str(content).encode()
            )
    finally:
        repo.close()


def _write_back(file: Path, mode: str, content: bytes) -> None:
    DEFAULT_FILE_BACKEND.mkdir(file.parent, parents=True, exist_ok=True)
    if mode == _SYMLINK_MODE:
        file.symlink_to(os.fsdecode(content))
        return
    atomic_write_bytes_if_changed(
        DEFAULT_FILE_BACKEND, file, content, tmp_path=file.with_name(WRITE_STAGING_NAME)
    )
    if mode == _EXECUTABLE_MODE:
        file.chmod(0o755)
