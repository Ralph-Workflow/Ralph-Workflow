from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.explore.pipeline import ReindexOptions, reindex
from ralph.mcp.explore.store import ExploreStore

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

pytestmark = pytest.mark.timeout_seconds(10)

_FILES = 5
_POLLS_BEFORE_PUBLISHING = 40


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    root.mkdir()
    for index in range(_FILES):
        (root / f"f{index}.py").write_text(f"def fn_{index}():\n    return {index}\n")
    return root


@pytest.fixture
def store(workspace: Path) -> Iterator[ExploreStore]:
    opened = ExploreStore(workspace / ".agent" / "ralph-explore", busy_timeout_ms=50)
    assert reindex(opened, workspace, options=ReindexOptions()).status == "ok"
    yield opened
    opened.close()


def _rebuild(store: ExploreStore, workspace: Path) -> str:
    return reindex(store, workspace, options=ReindexOptions(mode="full")).status


def test_a_rebuild_keeps_the_files_other_connections_have_open(
    store: ExploreStore, workspace: Path
) -> None:
    before = store.db_path.stat().st_ino

    assert _rebuild(store, workspace) == "ok"

    assert store.db_path.stat().st_ino == before


def test_an_open_connection_reads_and_writes_across_a_rebuild(
    store: ExploreStore, workspace: Path
) -> None:
    other = sqlite3.connect(store.db_path, isolation_level=None)
    try:
        assert other.execute("SELECT count(*) FROM files").fetchone()[0] == _FILES
        (workspace / "added.py").write_text("x = 1\n")

        assert _rebuild(store, workspace) == "ok"

        assert other.execute("SELECT count(*) FROM files").fetchone()[0] == _FILES + 1
        other.execute("INSERT INTO settings (key, value) VALUES ('from-other', 'kept')")
        assert store.get_setting("from-other") == "kept"
    finally:
        other.close()


def test_a_reader_in_a_transaction_keeps_its_old_view(store: ExploreStore, workspace: Path) -> None:
    reader = sqlite3.connect(store.db_path, isolation_level=None)
    try:
        reader.execute("BEGIN")
        assert reader.execute("SELECT count(*) FROM files").fetchone()[0] == _FILES
        (workspace / "added.py").write_text("x = 1\n")

        assert _rebuild(store, workspace) == "ok"

        assert store.count_files() == _FILES + 1
        assert reader.execute("SELECT count(*) FROM files").fetchone()[0] == _FILES
        reader.execute("COMMIT")
        assert reader.execute("SELECT count(*) FROM files").fetchone()[0] == _FILES + 1
    finally:
        reader.close()


def test_a_rebuild_waiting_for_another_writer_stops_when_cancelled(
    store: ExploreStore, workspace: Path
) -> None:
    (workspace / "added.py").write_text("x = 1\n")
    writer = sqlite3.connect(store.db_path, isolation_level=None)
    polls = 0

    def cancel() -> bool:
        nonlocal polls
        polls += 1
        if polls == 1:
            writer.execute("BEGIN IMMEDIATE")
        if polls > _POLLS_BEFORE_PUBLISHING:
            writer.execute("ROLLBACK")
            return True
        return False

    try:
        result = reindex(store, workspace, options=ReindexOptions(mode="full"), cancel=cancel)

        assert result.status == "cancelled"
        assert store.count_files() == _FILES
        assert _rebuild(store, workspace) == "ok"
        assert store.count_files() == _FILES + 1
    finally:
        writer.close()
