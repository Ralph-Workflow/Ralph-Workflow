from __future__ import annotations

import sqlite3
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from ralph.mcp.explore.handlers import ExploreIndex
from ralph.mcp.explore.serving import serving_metadata
from ralph.mcp.explore.store import ExploreStore

pytestmark = pytest.mark.timeout_seconds(5)


class _Session:
    def __init__(self, explore_index: ExploreIndex) -> None:
        self.explore_index = explore_index


def _on_another_thread[T](action: Callable[[], T]) -> T:
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(action).result(timeout=3)


def test_another_thread_never_reads_an_uncommitted_write(tmp_path: Path) -> None:
    store = ExploreStore(tmp_path)
    store.set_setting("probe", "committed")

    with store.transaction() as cursor:
        cursor.execute("UPDATE settings SET value = 'pending' WHERE key = 'probe'")
        seen = _on_another_thread(lambda: store.get_setting("probe"))

    assert seen == "committed"
    assert store.get_setting("probe") == "pending"
    store.close()


def test_a_rolled_back_transaction_keeps_another_threads_write(tmp_path: Path) -> None:
    store = ExploreStore(tmp_path, busy_timeout_ms=50)

    def write_from_another_thread() -> bool:
        try:
            store.set_setting("other", "kept")
        except sqlite3.OperationalError:
            return False
        return True

    reported_success = True
    with pytest.raises(RuntimeError, match="abandon"), store.transaction():
        reported_success = _on_another_thread(write_from_another_thread)
        raise RuntimeError("abandon")

    assert (store.get_setting("other") == "kept") is reported_success
    store.close()


def test_a_thread_that_already_read_the_store_survives_a_reopen(tmp_path: Path) -> None:
    store = ExploreStore(tmp_path)
    store.set_setting("probe", "value")
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert pool.submit(store.get_setting, "probe").result(timeout=3) == "value"
        store.reopen()
        assert pool.submit(store.get_setting, "probe").result(timeout=3) == "value"
    store.close()


def test_a_closed_store_is_closed_for_every_thread(tmp_path: Path) -> None:
    store = ExploreStore(tmp_path)
    store.set_setting("probe", "value")
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert pool.submit(store.get_setting, "probe").result(timeout=3) == "value"
        store.close()
        with pytest.raises(sqlite3.ProgrammingError):
            pool.submit(store.get_setting, "probe").result(timeout=3)


def test_an_unreadable_index_still_yields_serving_metadata(tmp_path: Path) -> None:
    ExploreStore(tmp_path).close()
    store = ExploreStore(tmp_path)
    store.close()
    handle = ExploreIndex(workspace_root=tmp_path, index_root=tmp_path, store=store)

    metadata = serving_metadata(_Session(handle), index_used=False, fallback_reason="indexer_error")

    assert metadata["fallback_reason"] == "indexer_error"
    assert metadata["index_used"] is False
