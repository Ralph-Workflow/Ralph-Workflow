from __future__ import annotations

import hashlib
import sys
import threading
import time
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from stat import S_ISDIR, S_ISREG, S_IXUSR
from typing import TYPE_CHECKING, Final, Protocol, runtime_checkable
from weakref import WeakSet

from loguru import logger

from ralph.git._own_repository import folder_with_git
from ralph.git.git_file_list import files_git_does_not_ignore, git_ignores_folder
from ralph.git.git_operation_error import GitOperationError
from ralph.workspace.awareness import _awareness_by_workspace, _awareness_lock

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Sequence
    from os import stat_result

    from ralph.workspace.protocol import Workspace

__all__ = [
    "DEFAULT_MAX_SNAPSHOT_FILES",
    "ENGINE_ROOT_RELATIVE_CACHE_PATHS",
    "MAX_LISTED_FILES",
    "DefaultWorkspaceChangeProbe",
    "WorkspaceChangeProbe",
    "snapshots_differ",
    "take_workspace_snapshot",
    "watch_a_checkout_move",
]

DEFAULT_MAX_SNAPSHOT_FILES: int = 1000
MAX_LISTED_FILES: Final = 50_000

ENGINE_ROOT_RELATIVE_CACHE_PATHS: frozenset[str] = frozenset(
    {
        "checkpoint.json",
        ".agents/mcp_config.json",
        ".cursor/mcp.json",
        ".kimi-code/mcp.json",
    }
)
_DELETED_FINGERPRINT = "__deleted__"
_VERSION_KEY = "__workspace_version__"
_DOUBT_KEY: Final = "__not_complete__"
_TOO_MANY: Final = "more files than the limit"
_NOT_LISTED: Final = "git did not list the files"
_NOTES: Final = frozenset({_VERSION_KEY, _DOUBT_KEY})

_IGNORED_ROOT_DIRECTORIES: frozenset[str] = frozenset(
    {
        ".agent",
        ".git",
        ".idea",
        ".vscode",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
    }
)
_IGNORED_FILE_SUFFIXES: tuple[str, ...] = (".pyc", ".pyo", ".swp", ".swo", "~")


def _normalize_workspace_path(path: str) -> str:
    p = path.replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    while p.startswith("/"):
        p = p[1:]
    return p


def _is_ignored_workspace_path(path: str) -> bool:
    norm = _normalize_workspace_path(path)
    if norm in ENGINE_ROOT_RELATIVE_CACHE_PATHS:
        return True
    parts = norm.split("/")
    first = parts[0] if parts else ""
    if first in _IGNORED_ROOT_DIRECTORIES:
        return True
    if any(part in _IGNORED_ROOT_DIRECTORIES for part in parts[:-1]):
        return True
    return any(p.endswith(_IGNORED_FILE_SUFFIXES) for p in parts)


@runtime_checkable
class _HasVersionCallable(Protocol):
    def version(self) -> object: ...


@runtime_checkable
class _HasVersionProp(Protocol):
    @property
    def version(self) -> object: ...


def _extract_workspace_version(workspace: Workspace) -> str | None:
    if isinstance(workspace, _HasVersionCallable):
        with suppress(Exception):
            val = workspace.version()
            if val is not None:
                return str(val)
    if isinstance(workspace, _HasVersionProp):
        with suppress(Exception):
            val = workspace.version
            if val is not None:
                return str(val)
    return None


@runtime_checkable
class _HasPeekDirtyPaths(Protocol):
    def peek_dirty_paths(self) -> Iterable[object]: ...


@runtime_checkable
class _HasDirtyPathsCallable(Protocol):
    def dirty_paths(self) -> Iterable[object]: ...


@runtime_checkable
class _HasDirtyPathsAttr(Protocol):
    @property
    def dirty_paths(self) -> Iterable[object]: ...


@runtime_checkable
class _HasInternalDirtyPaths(Protocol):
    @property
    def _dirty_paths(self) -> Iterable[object]: ...


def _extract_from_candidate(candidate: object) -> list[str] | None:
    if isinstance(candidate, _HasPeekDirtyPaths):
        with suppress(Exception):
            return [str(p) for p in candidate.peek_dirty_paths()]
    if isinstance(candidate, _HasDirtyPathsCallable):
        with suppress(Exception):
            return [str(p) for p in candidate.dirty_paths()]
    if isinstance(candidate, _HasDirtyPathsAttr):
        with suppress(Exception):
            return [str(p) for p in candidate.dirty_paths]
    if isinstance(candidate, _HasInternalDirtyPaths):
        with suppress(Exception):
            return [str(p) for p in candidate._dirty_paths]
    return None


@runtime_checkable
class _HasExploreIndex(Protocol):
    @property
    def explore_index(self) -> object: ...


@runtime_checkable
class _HasStore(Protocol):
    @property
    def store(self) -> object: ...


@runtime_checkable
class _HasAwareness(Protocol):
    @property
    def awareness(self) -> object: ...


@runtime_checkable
class _HasRoot(Protocol):
    @property
    def root(self) -> object: ...


def _extract_tracked_dirty_paths(workspace: Workspace) -> list[str] | None:
    res = _extract_from_candidate(workspace)
    if res is not None:
        return res

    if isinstance(workspace, _HasExploreIndex):
        exp = workspace.explore_index
        if isinstance(exp, _HasStore):
            res = _extract_from_candidate(exp.store)
            if res is not None:
                return res
        res = _extract_from_candidate(exp)
        if res is not None:
            return res

    if isinstance(workspace, _HasAwareness):
        res = _extract_from_candidate(workspace.awareness)
        if res is not None:
            return res

    if isinstance(workspace, _HasRoot):
        root = workspace.root
        if isinstance(root, (Path, str)):
            with suppress(Exception):
                key = str(Path(root).absolute())
                with _awareness_lock:
                    active = _awareness_by_workspace.get(key)
                if active is not None:
                    return _extract_from_candidate(active)

    return None


@runtime_checkable
class _HasIterFilesBounded(Protocol):
    def iter_files_bounded(self, base: str, *, limit: int) -> Iterable[object]: ...


@runtime_checkable
class _HasWalkFiles(Protocol):
    def walk_files(self, base: str) -> Iterable[object]: ...


_MAX_SCANNED_ENTRIES_PER_SNAPSHOT_FILE = 50


def _first_unignored(items: Iterable[object], limit: int) -> list[str]:
    result: list[str] = []
    scan_cap = max(limit, 1) * _MAX_SCANNED_ENTRIES_PER_SNAPSHOT_FILE
    for scanned, item in enumerate(items, start=1):
        norm = _normalize_workspace_path(str(item))
        if not _is_ignored_workspace_path(norm):
            result.append(norm)
            if len(result) >= limit:
                break
        if scanned >= scan_cap:
            break
    return sorted(result)


def _collect_file_paths(workspace: Workspace, limit: int) -> list[str]:
    if isinstance(workspace, _HasWalkFiles):
        with suppress(OSError, RuntimeError, ValueError, AttributeError):
            return _first_unignored(workspace.walk_files(""), limit)
    if isinstance(workspace, _HasIterFilesBounded):
        with suppress(Exception):
            return sorted(str(p) for p in workspace.iter_files_bounded("", limit=limit))
    with suppress(OSError, RuntimeError, ValueError, AttributeError):
        return _first_unignored(workspace.iter_files(""), limit)
    try:
        result: list[str] = []
        for item in workspace.list_dir("."):
            norm = _normalize_workspace_path(str(item))
            if _is_ignored_workspace_path(norm):
                continue
            if workspace.is_file(norm):
                result.append(norm)
                if len(result) >= limit:
                    break
        return sorted(result)
    except (OSError, RuntimeError, ValueError, AttributeError):
        return []


def _fingerprint(size: object, mtime: object, mode: object) -> str:
    executable = isinstance(mode, int) and bool(mode & S_IXUSR)
    return f"{size}:{mtime}:x" if executable else f"{size}:{mtime}"


def _fingerprint_file(workspace: Workspace, path: str) -> str | None:
    try:
        st = workspace.stat(path)
    except (OSError, RuntimeError, ValueError, AttributeError):
        return None
    if st.get("type") != "file":
        return None
    mtime = st.get("modified_unix")
    size = st.get("size_bytes", 0)
    if mtime is not None:
        return _fingerprint(size, mtime, st.get("mode"))
    try:
        content = workspace.read(path)
    except (OSError, RuntimeError, ValueError, AttributeError):
        return None
    digest = hashlib.sha256(content.encode("utf-8", errors="replace")).hexdigest()
    return f"{size}:{digest}"


def take_workspace_snapshot(
    workspace: Workspace,
    *,
    max_files: int = DEFAULT_MAX_SNAPSHOT_FILES,
) -> dict[str, str]:
    tracked_paths = _extract_tracked_dirty_paths(workspace)
    if tracked_paths is not None:
        snapshot = _versioned(workspace)
        snapshot.update(_tracked_fingerprints(workspace, tracked_paths, max_files=max_files))
        return snapshot
    return _walk_snapshot(workspace, max_files=max_files)


def _versioned(workspace: Workspace) -> dict[str, str]:
    ver = _extract_workspace_version(workspace)
    return {} if ver is None else {_VERSION_KEY: ver}


def _on_disk(path: Path) -> stat_result | None:
    try:
        return path.stat(follow_symlinks=False)
    except (OSError, ValueError):
        return None


def _listed_by_git(root: Path) -> tuple[dict[str, stat_result], bool]:
    files: dict[str, stat_result] = {}
    complete = True
    folders = [""]
    while folders:
        folder = folders.pop()
        listed = files_git_does_not_ignore(root / folder)
        complete = complete and not listed.unreadable
        for entry in listed.entries:
            path = f"{folder}{entry}"
            found = None if _is_ignored_workspace_path(path) else _on_disk(root / path)
            if found is None:
                continue
            if not S_ISDIR(found.st_mode):
                files[path] = found
            elif (root / path / ".git").exists():
                folders.append(f"{path}/")
    return files, complete


def _git_snapshot(workspace: Workspace, root: Path, *, max_listed: int) -> dict[str, str]:
    snapshot = _versioned(workspace)
    try:
        files, complete = _listed_by_git(root)
    except GitOperationError as exc:
        logger.warning("Whether the agent changed files cannot be told: {}", exc)
        return {**snapshot, _DOUBT_KEY: _NOT_LISTED}
    if not complete or len(files) > max_listed:
        snapshot[_DOUBT_KEY] = _TOO_MANY
    for path in sorted(files)[:max_listed]:
        found = files[path]
        mark = (
            _fingerprint(found.st_size, found.st_mtime, found.st_mode)
            if S_ISREG(found.st_mode)
            else _fingerprint_file(workspace, path)
        )
        if mark is not None:
            snapshot[path] = mark
    return snapshot


def _git_sees_into(root: Path) -> bool:
    top = folder_with_git(root)
    if top is None:
        return False
    try:
        return top == root or not git_ignores_folder(root)
    except GitOperationError:
        return True


def _walk_snapshot(
    workspace: Workspace, *, max_files: int, max_listed: int = MAX_LISTED_FILES
) -> dict[str, str]:
    root = _root_of(workspace)
    if root is not None and _git_sees_into(root):
        return _git_snapshot(workspace, root, max_listed=max_listed)
    snapshot = _versioned(workspace)
    for path in _collect_file_paths(workspace, limit=max_files):
        if _is_ignored_workspace_path(path):
            continue
        found = _fingerprint_file(workspace, path)
        if found is not None:
            snapshot[path] = found
    return snapshot


def _files_of(snapshot: dict[str, str]) -> dict[str, str]:
    return {path: mark for path, mark in snapshot.items() if path not in _NOTES}


def snapshots_differ(before: dict[str, str], after: dict[str, str]) -> bool | None:
    doubts = {snapshot[_DOUBT_KEY] for snapshot in (before, after) if _DOUBT_KEY in snapshot}
    if _NOT_LISTED in doubts:
        return None
    if _files_of(before) != _files_of(after) or before.get(_VERSION_KEY) != after.get(_VERSION_KEY):
        return True
    return None if doubts else False


def _tracked_fingerprints(
    workspace: Workspace,
    tracked_paths: Iterable[object],
    *,
    max_files: int,
) -> dict[str, str]:
    fingerprints: dict[str, str] = {}
    for raw_path in sorted({_normalize_workspace_path(str(p)) for p in tracked_paths}):
        if _is_ignored_workspace_path(raw_path):
            continue
        fp = _fingerprint_file(workspace, raw_path)
        fingerprints[raw_path] = fp if fp is not None else _DELETED_FINGERPRINT
        if len(fingerprints) >= max_files:
            break
    return fingerprints


def _tracked_paths_changed(
    workspace: Workspace,
    baseline: dict[str, str],
    *,
    walked_before: dict[str, str],
    max_files: int,
) -> bool | None:
    current = _extract_tracked_dirty_paths(workspace) or []
    after = _tracked_fingerprints(workspace, [*baseline, *current], max_files=max_files)
    unlisted = None if _DOUBT_KEY in walked_before else _DELETED_FINGERPRINT
    known = {path: baseline.get(path, walked_before.get(path, unlisted)) for path in after}
    if any(known[path] not in {None, fingerprint} for path, fingerprint in after.items()):
        return True
    return None if None in known.values() or len(after) >= max_files else False


@runtime_checkable
class _WorkspaceChangeProbe(Protocol):
    def observe_before(self, phase: str, workspace: Workspace) -> None: ...

    def has_changed(self, phase: str, workspace: Workspace) -> bool | None: ...


WorkspaceChangeProbe = _WorkspaceChangeProbe


type _FileState = tuple[str, int]

_LINUX_CLOCK_REALTIME_COARSE: Final[int] = 5


def _now_on_the_file_clock_ns() -> int:
    if sys.platform == "linux":
        with suppress(OSError):
            return time.clock_gettime_ns(_LINUX_CLOCK_REALTIME_COARSE)
    return time.time_ns()


def _file_states(root: Path, paths: Iterable[str]) -> dict[str, _FileState]:
    states: dict[str, _FileState] = {}
    for path in paths:
        try:
            found = (root / path).stat()
        except (OSError, ValueError):
            continue
        if S_ISREG(found.st_mode):
            mark = _fingerprint(found.st_size, found.st_mtime, found.st_mode)
            states[path] = (mark, found.st_ctime_ns)
    return states


@dataclass
class _Baseline:
    root: Path | None
    began_ns: int
    version: str | None
    walked: dict[str, str]
    tracked: dict[str, str]
    checkout_moved: bool = False
    changed: bool = False

    def note_changes_before_the_move(
        self, paths: Sequence[str], found: dict[str, _FileState]
    ) -> None:
        self.changed = self.changed or any(self._differs(path, found.get(path)) for path in paths)

    def _differs(self, path: str, found: _FileState | None) -> bool:
        known = self.tracked.get(path, self.walked.get(path))
        if known is None:
            return found is not None and found[1] >= self.began_ns
        return known != (_DELETED_FINGERPRINT if found is None else found[0])

    def take_over_moved_files(self, paths: Sequence[str], found: dict[str, _FileState]) -> None:
        self.checkout_moved = True
        for path in paths:
            self.walked.pop(path, None)
            self.tracked.pop(path, None)
            if path in found:
                self.walked[path] = found[path][0]

    def differs_from_now(self, walked_now: dict[str, str]) -> bool | None:
        if self.root is None or not self.checkout_moved:
            return snapshots_differ(self.walked, walked_now)
        paths = (self.walked.keys() | walked_now.keys()) - _NOTES
        found = _file_states(self.root, paths)
        if any(self._differs(path, found.get(path)) for path in paths):
            return True
        return None if _DOUBT_KEY in self.walked or _DOUBT_KEY in walked_now else False


def _root_of(workspace: Workspace) -> Path | None:
    root = workspace.root if isinstance(workspace, _HasRoot) else None
    return Path(root).resolve() if isinstance(root, (Path, str)) else None


_moves = threading.RLock()
_probes: WeakSet[DefaultWorkspaceChangeProbe] = WeakSet()


@contextmanager
def watch_a_checkout_move(
    root: Path, incoming_paths: Callable[[], Iterable[str]]
) -> Iterator[None]:
    with _moves:
        place = root.resolve()
        baselines = [each for probe in _probes for each in probe.baselines_of(place)]
        if not baselines:
            yield
            return
        paths = [path for path in incoming_paths() if not _is_ignored_workspace_path(path)]
        found = _file_states(place, paths)
        for baseline in baselines:
            baseline.note_changes_before_the_move(paths, found)
        yield
        written = _file_states(place, paths)
        for baseline in baselines:
            baseline.take_over_moved_files(paths, written)


class DefaultWorkspaceChangeProbe:
    def __init__(
        self, *, max_files: int = DEFAULT_MAX_SNAPSHOT_FILES, max_listed: int = MAX_LISTED_FILES
    ) -> None:
        self._baselines: dict[str, _Baseline] = {}
        self._max_files = max_files
        self._max_listed = max_listed
        with _moves:
            _probes.add(self)

    def baselines_of(self, root: Path) -> list[_Baseline]:
        return [baseline for baseline in self._baselines.values() if baseline.root == root]

    def observe_before(self, phase: str, workspace: Workspace) -> None:
        with _moves:
            began_ns = _now_on_the_file_clock_ns()
            tracked = _extract_tracked_dirty_paths(workspace) or []
            self._baselines[phase] = _Baseline(
                root=_root_of(workspace),
                began_ns=began_ns,
                version=_extract_workspace_version(workspace),
                walked=self._files_now(workspace),
                tracked=_tracked_fingerprints(workspace, tracked, max_files=self._max_files),
            )

    def _files_now(self, workspace: Workspace) -> dict[str, str]:
        return _walk_snapshot(workspace, max_files=self._max_files, max_listed=self._max_listed)

    def has_changed(self, phase: str, workspace: Workspace) -> bool | None:
        with _moves:
            before = self._baselines.pop(phase, None)
            if before is None:
                return None
            version = _extract_workspace_version(workspace)
            if before.version is not None and version not in {None, before.version}:
                return True
            walked = before.changed or before.differs_from_now(self._files_now(workspace))
            if walked:
                return True
            tracked = _tracked_paths_changed(
                workspace,
                before.tracked,
                walked_before=before.walked,
                max_files=self._max_files,
            )
            return tracked if walked is False else tracked or None
