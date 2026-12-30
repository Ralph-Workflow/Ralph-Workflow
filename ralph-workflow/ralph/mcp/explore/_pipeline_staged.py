from __future__ import annotations

import logging
import shutil
import uuid
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

from ralph.mcp.explore._pipeline_state import (
    ReindexOptions,
    ReindexResult,
    _ReindexCancelledError,
    _ReindexState,
    _ReindexTimeoutError,
)
from ralph.mcp.explore._store_types import real_clock_seconds
from ralph.mcp.explore.store import ExploreStore

logger = logging.getLogger(__name__)


def _staged_full_reindex(
    store: ExploreStore,
    workspace_root: Path,
    *,
    options: ReindexOptions,
    now_fn: Callable[[], float],
    state: _ReindexState,
    cancel: Callable[[], bool] | None,
) -> ReindexResult:
    staging_dir = store.index_dir / f".staging-full-{uuid.uuid4().hex}"
    staging_dir.mkdir(parents=True, exist_ok=True)
    try:
        staging = ExploreStore(staging_dir)
        try:
            elapsed_ms = max(0, int((now_fn() - state.started_at) * 1000))
            remaining_ms = max(1, options.timeout_ms - elapsed_ms)
            inner_opts = ReindexOptions(
                mode="changed",
                timeout_ms=remaining_ms,
                path_scope=options.path_scope,
                clock=options.clock,
                structure_extractor=options.structure_extractor,
            )
            from ralph.mcp.explore.pipeline import reindex

            inner_result = reindex(
                staging,
                workspace_root,
                options=inner_opts,
                cancel=cancel,
            )
            with suppress(Exception):
                staging._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        finally:
            staging.close()
        if inner_result.status == "cancelled":
            return _finalize(store, state, status="cancelled", now_fn=now_fn)
        if inner_result.status == "timed_out":
            return _finalize(store, state, status="timed_out", now_fn=now_fn)
        if inner_result.status != "ok":
            return _finalize(
                store,
                state,
                status="failed",
                now_fn=now_fn,
                error_summary=inner_result.error_summary
                or f"staged full reindex returned {inner_result.status}",
            )
        state.parse_count += inner_result.parse_count
        state.changed_paths.extend(inner_result.changed_files)
        state.failed_paths.extend(inner_result.failed_files)
        if (now_fn() - state.started_at) * 1000 > state.deadline_ms:
            state.timed_out = True
            return _finalize(
                store,
                state,
                status="timed_out",
                now_fn=now_fn,
                error_summary="swap skipped: outer deadline exceeded",
            )
        if cancel is not None and cancel():
            return _finalize(
                store,
                state,
                status="cancelled",
                now_fn=now_fn,
                error_summary="swap skipped: cancellation requested",
            )
        try:
            _publish_staged_index(
                store,
                staging_dir,
                started_at=state.started_at,
                deadline_ms=state.deadline_ms,
                now_fn=now_fn,
                cancel=cancel,
            )
        except _ReindexTimeoutError:
            return _finalize(
                store,
                state,
                status="timed_out",
                now_fn=now_fn,
                error_summary="swap timed out before completion",
            )
        except _ReindexCancelledError:
            return _finalize(
                store,
                state,
                status="cancelled",
                now_fn=now_fn,
                error_summary="swap cancelled before completion",
            )
        return _finalize(store, state, status="ok", now_fn=now_fn)
    finally:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)


def _publish_staged_index(
    store: ExploreStore,
    staging_dir: Path,
    *,
    started_at: float,
    deadline_ms: int,
    now_fn: Callable[[], float],
    cancel: Callable[[], bool] | None,
) -> None:
    def stop_when_out_of_time() -> None:
        if (now_fn() - started_at) * 1000 > deadline_ms:
            raise _ReindexTimeoutError("deadline exceeded before the index was published")
        if cancel is not None and cancel():
            raise _ReindexCancelledError("cancelled before the index was published")

    stop_when_out_of_time()
    store.publish_from(staging_dir / store.db_path.name, while_waiting=stop_when_out_of_time)


def _finalize(
    store: ExploreStore,
    state: _ReindexState,
    *,
    status: str,
    now_fn: Callable[[], float],
    error_summary: str | None = None,
) -> ReindexResult:
    finished_monotonic = now_fn()
    elapsed_seconds = finished_monotonic - state.started_at
    finished_at = real_clock_seconds()
    error = error_summary if error_summary is not None else state.error_summary
    store.record_job(
        job_id=state.job_id,
        generation=int(store.get_setting("current_generation") or 0),
        status=status,
        started_at=finished_at - elapsed_seconds,
        finished_at=finished_at,
        files_seen=len(state.changed_paths) + len(state.failed_paths),
        files_changed=len(state.changed_paths),
        files_failed=len(state.failed_paths),
        error_summary=error,
        now=finished_at,
    )
    return ReindexResult(
        job_id=state.job_id,
        generation=int(store.get_setting("current_generation") or 0),
        status=status,
        changed_files=tuple(state.changed_paths),
        failed_files=tuple(state.failed_paths),
        parse_count=state.parse_count,
        dirty_paths_count=state.dirty_paths_count,
        elapsed_seconds=elapsed_seconds,
        error_summary=error,
    )
