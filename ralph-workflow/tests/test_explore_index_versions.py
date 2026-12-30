from __future__ import annotations

import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.explore.handlers import build_explore_index
from ralph.mcp.explore.pipeline import ReindexOptions, reindex
from ralph.mcp.explore.recovery import build_scheduler, run_recovery_action
from ralph.mcp.explore.store import SCHEMA_VERSION, ExploreStore

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.timeout_seconds(5)

OLD_INDEX_NAME = "index.sqlite"
OLD_SCHEMA = """
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE files (path TEXT PRIMARY KEY);
CREATE TABLE chunks (chunk_id TEXT PRIMARY KEY, path TEXT NOT NULL, fts_rowid INTEGER);
CREATE VIRTUAL TABLE chunks_fts USING fts5(text, path UNINDEXED, chunk_id UNINDEXED);
INSERT INTO settings VALUES ('schema_version', 'explore-v2'), ('current_generation', '7');
INSERT INTO files VALUES ('gone.py');
INSERT INTO chunks_fts VALUES ('def hello', 'gone.py', 'c1');
INSERT INTO chunks VALUES ('c1', 'gone.py', 1);
"""


def _workspace_with_old_index(tmp_path: Path) -> tuple[Path, Path]:
    workspace = tmp_path / "ws"
    index_dir = workspace / ".agent" / "ralph-explore"
    index_dir.mkdir(parents=True)
    (workspace / "hello.py").write_text("def hello():\n    return 'world'\n")
    old_index = index_dir / OLD_INDEX_NAME
    with closing(sqlite3.connect(old_index)) as connection:
        connection.executescript(OLD_SCHEMA)
    return workspace, old_index


def _table_names(database: Path) -> set[str]:
    with closing(sqlite3.connect(database)) as connection:
        return {str(row[0]) for row in connection.execute("SELECT name FROM sqlite_master")}


def _assert_old_build_still_works(connection: sqlite3.Connection) -> None:
    version = connection.execute(
        "SELECT value FROM settings WHERE key = 'schema_version'"
    ).fetchone()
    assert version == ("explore-v2",)
    connection.execute("INSERT INTO chunks_fts VALUES ('def later', 'later.py', 'c2')")
    connection.commit()
    found = connection.execute(
        "SELECT chunk_id FROM chunks_fts WHERE chunks_fts MATCH 'hello OR later' ORDER BY chunk_id"
    ).fetchall()
    assert found[0] == ("c1",)
    assert ("c2",) in found


def test_store_keeps_no_full_text_copy_of_the_files(tmp_path: Path) -> None:
    store = ExploreStore(tmp_path / "index")
    try:
        names = _table_names(store.db_path)
    finally:
        store.close()
    assert not [name for name in names if name.startswith("chunks_fts")]


def test_index_file_name_carries_the_schema_version(tmp_path: Path) -> None:
    store = ExploreStore(tmp_path / "index")
    try:
        assert store.db_path.stem.rpartition("-")[2] == SCHEMA_VERSION.rpartition("-")[2]
    finally:
        store.close()


def test_first_start_beside_an_older_index_builds_a_fresh_one(tmp_path: Path) -> None:
    workspace, _old_index = _workspace_with_old_index(tmp_path)
    handle = build_explore_index(workspace)
    try:
        assert handle.generation == 0
        result = reindex(handle.store, workspace, options=ReindexOptions(timeout_ms=5_000))
        assert result.status == "ok", result.error_summary
        assert [row.path for row in handle.store.iter_files()] == ["hello.py"]
    finally:
        handle.store.close()


def test_running_older_build_keeps_its_own_index(tmp_path: Path) -> None:
    workspace, old_index = _workspace_with_old_index(tmp_path)
    with closing(sqlite3.connect(old_index)) as old_build:
        handle = build_explore_index(workspace)
        try:
            reindex(handle.store, workspace, options=ReindexOptions(timeout_ms=5_000))
            _assert_old_build_still_works(old_build)
        finally:
            handle.store.close()
    with closing(sqlite3.connect(old_index)) as downgraded_build:
        assert downgraded_build.execute("SELECT COUNT(*) FROM chunks_fts").fetchone() == (2,)


def test_recovery_rebuild_leaves_the_older_index_alone(tmp_path: Path) -> None:
    workspace, old_index = _workspace_with_old_index(tmp_path)
    store = ExploreStore(old_index.parent)
    own_index = store.db_path
    store.close()
    own_index.write_bytes(b"not a database")
    abandoned_own = old_index.parent / ".staging-full-own"
    abandoned_own.mkdir()
    (abandoned_own / own_index.name).write_bytes(b"")
    building_old = old_index.parent / ".staging-full-old"
    building_old.mkdir()
    (building_old / OLD_INDEX_NAME).write_bytes(b"")

    snapshot = run_recovery_action(
        build_scheduler(workspace),
        workspace_root=workspace,
        fault_code="index_corrupt",
        timeout_ms=5_000,
    )

    assert snapshot["rebuild_status"] == "ok"
    assert not abandoned_own.exists()
    assert building_old.exists()
    with closing(sqlite3.connect(old_index)) as old_build:
        _assert_old_build_still_works(old_build)


@pytest.mark.parametrize(
    "query",
    [
        "SELECT * FROM symbols WHERE name = 'hello'",
        "SELECT * FROM symbols WHERE qualified_name = 'hello'",
    ],
)
def test_a_symbol_lookup_does_not_read_the_whole_table(tmp_path: Path, query: str) -> None:
    store = ExploreStore(tmp_path / "index")
    try:
        with closing(sqlite3.connect(store.db_path)) as connection:
            plan = connection.execute(f"EXPLAIN QUERY PLAN {query}").fetchall()
    finally:
        store.close()
    assert [row[3].split()[0] for row in plan] == ["SEARCH"]
