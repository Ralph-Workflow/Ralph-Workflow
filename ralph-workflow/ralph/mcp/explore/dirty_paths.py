from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Sequence
from typing import Protocol, TypeGuard

from ralph._typed_attrs import attr_or_none
from ralph.mcp.explore._bounded_state import BoundedKeyValueStore
from ralph.mcp.explore._burst_scheduler import BurstDebounceScheduler
from ralph.mcp.explore.index_guard import index_is_bypassed, report_index_error
from ralph.mcp.explore.store import (
    EvidenceRow,
    ExploreStore,
    FileRow,
    SpanRow,
    SymbolRow,
    normalize_index_path,
)
from ralph.workspace.awareness import awareness_for_workspace


class _SymbolLike(Protocol):
    @property
    def path(self) -> str: ...

    @property
    def qualified_name(self) -> str: ...

    @property
    def kind(self) -> str: ...

    @property
    def symbol_id(self) -> str: ...

    @property
    def span_id(self) -> str: ...


class ExploreIndexLike(Protocol):
    def mark_dirty(
        self, paths: list[str], *, source_tool: str, reason: str = "mutated"
    ) -> None: ...

    @property
    def store(self) -> ExploreStoreLike | None: ...

    @property
    def reindex_in_progress(self) -> bool: ...


class ExploreStoreLike(Protocol):
    def get_setting(self, key: str) -> str | None: ...

    def peek_dirty_paths(self) -> list[str]: ...

    def has_deleted_files(self) -> bool: ...

    def count_deleted_files(self) -> int: ...

    def iter_files(self) -> object: ...

    def file_paths(self) -> list[str]: ...

    def iter_symbols(self, path: str | None = None) -> object: ...

    def find_symbols(
        self,
        *,
        name: str | None = None,
        qualified_name: str | None = None,
        path: str | None = None,
    ) -> Sequence[SymbolRow]: ...

    def insert_evidence(self, row: EvidenceRow) -> None: ...

    def get_evidence(self, evidence_id: str) -> EvidenceRow | None: ...

    def get_tombstone(self, evidence_id: str) -> sqlite3.Row | None: ...

    def get_span(self, span_id: str) -> SpanRow | None: ...

    def get_file(self, path: str) -> FileRow | None: ...

    def mark_dirty(
        self,
        path: str,
        *,
        reason: str,
        source_tool: str,
        now: float | None = None,
    ) -> None: ...


class NoOpExploreIndex:
    def mark_dirty(self, paths: list[str], *, source_tool: str, reason: str = "mutated") -> None:
        del paths, source_tool, reason

    @property
    def store(self) -> None:
        return None

    @property
    def reindex_in_progress(self) -> bool:
        return False


def _is_explore_index(value: object) -> TypeGuard[ExploreIndexLike]:
    return value is not None


def resolve_explore_index(session: object) -> ExploreIndexLike | None:
    if index_is_bypassed():
        return None
    handle = attr_or_none(session, "explore_index")
    if not _is_explore_index(handle):
        return None
    return handle


_PENDING_LOCK = threading.Lock()
_PENDING_MARKS: BoundedKeyValueStore[tuple[int, str], tuple[ExploreIndexLike, str, str]] = (
    BoundedKeyValueStore()
)


def _enqueue_mark(
    handle: ExploreIndexLike,
    normalized: str,
    *,
    source_tool: str,
    reason: str,
) -> None:
    key = (id(handle), normalized)
    with _PENDING_LOCK:
        is_new = key not in _PENDING_MARKS
        _PENDING_MARKS[key] = (handle, source_tool, reason)
    if is_new:
        try:
            handle.mark_dirty([normalized], source_tool=source_tool, reason=reason)
        except sqlite3.Error as exc:
            _retain_unmarked_path(handle, normalized, exc)
    _dirty_scheduler.mark(lambda: None)
    _dirty_scheduler.fire_if_due()


def _retain_unmarked_path(handle: ExploreIndexLike, normalized: str, exc: sqlite3.Error) -> None:
    store = handle.store
    if not isinstance(store, ExploreStore):
        raise exc
    awareness_for_workspace(store.index_dir.parent.parent).requeue(
        [normalized], cause="dirty_mark_failed"
    )
    report_index_error(store, exc)


def _drain_pending_marks() -> None:
    with _PENDING_LOCK:
        _PENDING_MARKS.clear()


def _system_clock() -> float:
    return time.monotonic()


_dirty_scheduler: BurstDebounceScheduler = BurstDebounceScheduler(
    clock=_system_clock,
    on_fire=_drain_pending_marks,
    debounce_window=0.05,
)


def _index_key(path: str) -> str | None:
    try:
        return normalize_index_path(path)
    except ValueError:
        return None


def mark_path(
    handle: ExploreIndexLike | None,
    *,
    path: str,
    source_tool: str,
    reason: str = "mutated",
) -> None:
    mark_paths(handle, paths=[path], source_tool=source_tool, reason=reason)


def mark_paths(
    handle: ExploreIndexLike | None,
    *,
    paths: list[str],
    source_tool: str,
    reason: str = "mutated",
) -> None:
    if handle is None:
        return
    for raw in paths:
        normalized = _index_key(raw)
        if normalized is not None:
            _enqueue_mark(handle, normalized, source_tool=source_tool, reason=reason)


def build_sqlite_index_handle(
    store: ExploreStore,
) -> ExploreIndexLike:

    class _SqliteIndex:
        def mark_dirty(
            self, paths: list[str], *, source_tool: str, reason: str = "mutated"
        ) -> None:
            for path in paths:
                store.mark_dirty(path, reason=reason, source_tool=source_tool)

        @property
        def store(self) -> ExploreStoreLike | None:
            return store

        @property
        def reindex_in_progress(self) -> bool:
            return False

    return _SqliteIndex()


__all__ = [
    "ExploreIndexLike",
    "NoOpExploreIndex",
    "build_sqlite_index_handle",
    "mark_path",
    "mark_paths",
    "resolve_explore_index",
]
