from __future__ import annotations

import contextlib
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Final, Protocol

from loguru import logger

from ralph.agents.system_clock import SystemClock
from ralph.mcp.explore._bounded_state import BoundedKeyValueStore
from ralph.mcp.explore._narrowing import fetch_all_rows, fetch_one_row
from ralph.mcp.explore._schema_mismatch_error import ExploreSchemaMismatchError
from ralph.mcp.explore._store_types import _DDL
from ralph.mcp.explore.recovery import (
    enqueue_recovery,
    pending_recovery_code,
    release_advisory_lock,
    try_advisory_lock,
)
from ralph.mcp.explore.store import (
    DEFAULT_INDEX_DB,
    DEFAULT_INDEX_ROOT,
    ExploreStore,
    row_str,
)

_PRIMARY_CODE_MASK: Final[int] = 0xFF
_DAMAGE_CODES: Final[frozenset[int]] = frozenset(
    {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_ERROR}
)
_COLUMNS_QUERY: Final[str] = (
    "SELECT m.name || '.' || c.name AS entry FROM sqlite_master AS m "
    "JOIN pragma_table_info(m.name) AS c WHERE m.type = 'table'"
)
_LOCK_ATTEMPTS: Final[int] = 10
_LOCK_WAIT_SECONDS: Final[float] = 0.05

_INDEX_BYPASSED: ContextVar[bool] = ContextVar("explore_index_bypassed", default=False)
_WARNED_LOCK = threading.Lock()
_WARNED: BoundedKeyValueStore[tuple[str, str], bool] = BoundedKeyValueStore()


class _HasSettings(Protocol):
    def get_setting(self, key: str) -> str | None: ...


class _HasIndexDir(Protocol):
    @property
    def index_dir(self) -> Path: ...

    def maybe_reopen_after_swap(self) -> bool: ...


@contextmanager
def index_bypassed() -> Iterator[None]:
    token = _INDEX_BYPASSED.set(True)
    try:
        yield
    finally:
        _INDEX_BYPASSED.reset(token)


def index_is_bypassed() -> bool:
    return _INDEX_BYPASSED.get()


def suggests_damage(exc: BaseException) -> bool:
    if isinstance(exc, ExploreSchemaMismatchError):
        return True
    if not isinstance(exc, sqlite3.DatabaseError):
        return False
    code: object = getattr(exc, "sqlite_errorcode", None)
    return isinstance(code, int) and code & _PRIMARY_CODE_MASK in _DAMAGE_CODES


def warn_index_unusable(index_dir: Path, exc: BaseException) -> None:
    key = (str(index_dir), str(exc))
    with _WARNED_LOCK:
        if key in _WARNED:
            return
        _WARNED[key] = True
    logger.warning(
        "Search index {} cannot be used ({}). Search still works: it reads the files directly.",
        index_dir / DEFAULT_INDEX_DB,
        exc,
    )


def report_index_error(store: _HasIndexDir, exc: Exception) -> None:
    if suggests_damage(exc) and repair_index(store.index_dir, exc):
        with contextlib.suppress(sqlite3.Error, OSError):
            if store.maybe_reopen_after_swap():
                return
    warn_index_unusable(store.index_dir, exc)


def repair_index(index_dir: Path, exc: Exception) -> bool:
    workspace_root = index_dir.parent.parent
    if index_dir != workspace_root / DEFAULT_INDEX_ROOT:
        return False
    try:
        if not _acquire_index_lock(workspace_root):
            return False
        try:
            if _index_is_sound(index_dir):
                return True
            for suffix in ("-wal", "-shm", ""):
                (index_dir / f"{DEFAULT_INDEX_DB}{suffix}").unlink(missing_ok=True)
            ExploreStore(index_dir).close()
        finally:
            release_advisory_lock()
    except (OSError, sqlite3.Error):
        return False
    _announce_rebuild(index_dir, exc)
    return True


def announce_empty_index(index_dir: Path) -> None:
    _announce_rebuild(index_dir, "the file was empty")


def _announce_rebuild(index_dir: Path, cause: object) -> None:
    logger.warning(
        "Search index {} was damaged or outdated ({}). Ralph replaced it and is rebuilding it. "
        "Search still works: it reads the files directly until then.",
        index_dir / DEFAULT_INDEX_DB,
        cause,
    )
    enqueue_recovery(
        index_dir.parent.parent, "no_committed_generation", message=f"replaced: {cause}"
    )


def index_is_built(store: _HasSettings) -> bool:
    return (store.get_setting("current_generation") or "0") != "0"


def request_index_build(store: object) -> None:
    if not isinstance(store, ExploreStore):
        return
    workspace_root = store.index_dir.parent.parent
    if store.index_dir != workspace_root / DEFAULT_INDEX_ROOT:
        return
    if pending_recovery_code(workspace_root) is None:
        enqueue_recovery(workspace_root, "no_committed_generation", message="asked by a search")


def _acquire_index_lock(workspace_root: Path) -> bool:
    for attempt in range(_LOCK_ATTEMPTS):
        if attempt:
            SystemClock().sleep(_LOCK_WAIT_SECONDS)
        if try_advisory_lock(workspace_root):
            return True
    return False


def _index_is_sound(index_dir: Path) -> bool:
    from ralph.mcp.explore.pipeline import EXTRACTOR_VERSION

    try:
        store = ExploreStore(index_dir)
        try:
            if store.get_setting("extractor_version") not in (None, EXTRACTOR_VERSION):
                return False
            connection = store._conn
            verdict = fetch_one_row(connection.execute("PRAGMA quick_check(1)"))
            return (
                verdict is not None
                and row_str(verdict, "quick_check") == "ok"
                and _columns(connection) >= _expected_columns()
            )
        finally:
            store.close()
    except (sqlite3.DatabaseError, ExploreSchemaMismatchError) as exc:
        if suggests_damage(exc):
            return False
        raise


def _expected_columns() -> frozenset[str]:
    with contextlib.closing(sqlite3.connect(":memory:")) as reference:
        reference.row_factory = sqlite3.Row
        for statement in _DDL:
            reference.execute(statement)
        return _columns(reference)


def _columns(connection: sqlite3.Connection) -> frozenset[str]:
    return frozenset(
        row_str(row, "entry") for row in fetch_all_rows(connection.execute(_COLUMNS_QUERY))
    )


__all__ = [
    "announce_empty_index",
    "index_bypassed",
    "index_is_built",
    "index_is_bypassed",
    "repair_index",
    "report_index_error",
    "request_index_build",
    "suggests_damage",
    "warn_index_unusable",
]
