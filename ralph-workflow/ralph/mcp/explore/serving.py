from __future__ import annotations

import contextlib
import sqlite3
import time
from typing import TYPE_CHECKING, Final, cast

from ralph.mcp.explore.handlers import ExploreIndex
from ralph.mcp.explore.index_guard import index_is_built, index_is_bypassed

if TYPE_CHECKING:
    from ralph.mcp.explore.store import ExploreStore


CANONICAL_REASON_CODES: Final[frozenset[str]] = frozenset(
    {
        "no_committed_generation",
        "version_mismatch",
        "index_corrupt",
        "interrupted_build",
        "index_locked",
        "index_unwritable",
        "index_read_only",
        "index_stale_scope",
        "ignore_rule_changed",
        "hard_file_skipped",
        "timeout_exceeded",
        "indexer_error",
        "resource_pressure",
        "workspace_moved",
        "no_index_handle",
    }
)

DEFAULT_STALENESS_THRESHOLD: Final[float] = 0.05
_STALENESS_CACHE_ENTRY_LEN: Final[int] = 2


def serving_metadata(
    session: object,
    *,
    index_used: bool,
    fallback_reason: str | None,
) -> dict[str, object]:
    if fallback_reason is not None and fallback_reason not in CANONICAL_REASON_CODES:
        raise ValueError(
            f"unknown fallback_reason {fallback_reason!r}; "
            f"must be one of {sorted(CANONICAL_REASON_CODES)}"
        )
    raw_handle: object = getattr(session, "explore_index", None)
    handle: ExploreIndex | None = (
        raw_handle if isinstance(raw_handle, ExploreIndex) and not index_is_bypassed() else None
    )
    if index_used and handle is not None and not _is_built(handle):
        index_used = False
        fallback_reason = "no_committed_generation"
    block: dict[str, object] = {
        "index_used": bool(index_used),
        "fallback_reason": fallback_reason,
    }
    block["index_staleness"] = _staleness_block(handle)
    return block


def _is_built(handle: ExploreIndex) -> bool:
    try:
        return index_is_built(handle.store)
    except (sqlite3.Error, OSError):
        return False


def _staleness_block(handle: ExploreIndex | None) -> dict[str, object]:
    if handle is None:
        return {
            "stale_paths_count": 0,
            "last_refresh_age": None,
            "recovery_willfallback": False,
        }
    store: ExploreStore = handle.store
    try:
        dirty_paths = list(store.peek_dirty_paths())
    except (sqlite3.Error, OSError, RuntimeError, ValueError, KeyError, AttributeError, TypeError):
        dirty_paths = []
    try:
        deleted_count = int(store.count_deleted_files())
    except (sqlite3.Error, OSError, RuntimeError, ValueError, KeyError, AttributeError, TypeError):
        deleted_count = 0
    stale_paths_count = len(dirty_paths) + deleted_count
    last_refresh_age: float | None = None
    try:
        latest = store.latest_job()
    except (sqlite3.Error, OSError, RuntimeError, ValueError, KeyError, AttributeError, TypeError):
        latest = None
    finished_at: float | None = None
    if latest is not None:
        try:
            fin_obj: object = latest["finished_at"]
            if isinstance(fin_obj, (int, float)):
                finished_at = float(fin_obj)
                if finished_at > 0:
                    last_refresh_age = max(0.0, time.time() - finished_at)
        except (KeyError, TypeError, ValueError, IndexError):
            last_refresh_age = None
    raw_cached: object = getattr(handle, "staleness_block_cache", None)
    cached: tuple[tuple[int, int, float | None, int], dict[str, object]] | None
    if (
        raw_cached is None
        or not isinstance(raw_cached, tuple)
        or len(raw_cached) != _STALENESS_CACHE_ENTRY_LEN
    ):
        cached = None
    else:
        cached = cast(
            "tuple[tuple[int, int, float | None, int], dict[str, object]]",
            raw_cached,
        )
    try:
        generation = int(store.get_setting("current_generation") or 0)
    except (sqlite3.Error, OSError, RuntimeError, ValueError, KeyError, AttributeError, TypeError):
        generation = 0
    signature = (
        stale_paths_count,
        int(finished_at) if finished_at is not None else 0,
        finished_at,
        generation,
    )
    if cached is not None and cached[0] == signature:
        cached_block = dict(cached[1])
        if last_refresh_age is not None:
            cached_block["last_refresh_age"] = last_refresh_age
        with contextlib.suppress(Exception):
            handle.staleness_block_cache = (signature, cached_block)
        return cached_block
    recovery_willfallback = False
    if stale_paths_count > 0:
        try:
            total = int(store.count_files())
        except (
            sqlite3.Error,
            OSError,
            RuntimeError,
            ValueError,
            KeyError,
            AttributeError,
            TypeError,
        ):
            total = 0
        if total > 0:
            share = stale_paths_count / max(1, total)
            recovery_willfallback = share > DEFAULT_STALENESS_THRESHOLD
    result: dict[str, object] = {
        "stale_paths_count": stale_paths_count,
        "last_refresh_age": last_refresh_age,
        "recovery_willfallback": recovery_willfallback,
    }
    with contextlib.suppress(Exception):
        handle.staleness_block_cache = (signature, result)
    return result


def attach_serving_metadata(
    payload: dict[str, object],
    session: object,
    *,
    index_used: bool,
    fallback_reason: str | None,
) -> dict[str, object]:
    payload.update(
        serving_metadata(session, index_used=index_used, fallback_reason=fallback_reason)
    )
    return payload


__all__ = [
    "CANONICAL_REASON_CODES",
    "DEFAULT_STALENESS_THRESHOLD",
    "attach_serving_metadata",
    "serving_metadata",
]
