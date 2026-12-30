from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.mcp.explore import recovery
from ralph.mcp.explore.handlers import ExploreIndex, open_explore_index
from ralph.mcp.explore.index_guard import repair_index
from ralph.mcp.explore.pipeline import ReindexOptions, reindex
from ralph.mcp.explore.store import DEFAULT_INDEX_DB, ExploreStore
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.server.runtime_session import FileBackedSession
from ralph.mcp.tools.bridge import build_ralph_tool_registry
from ralph.mcp.tools.tool_result import ToolResult
from ralph.workspace.awareness import awareness_for_workspace
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

pytestmark = pytest.mark.timeout_seconds(5)

CAPABILITIES = {
    "WorkspaceRead",
    "WorkspaceMetadataRead",
    "WorkspaceEdit",
    "WorkspaceWriteAny",
    "WorkspaceWriteTracked",
    "WorkspaceWriteEphemeral",
    "GitStatusRead",
}
PAGE_BYTES = 4096


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    root.mkdir()
    for number in range(20):
        (root / f"m{number}.py").write_text(f"def hello_{number}():\n    return {number}\n")
    return root


@pytest.fixture
def warnings() -> Iterator[list[str]]:
    seen: list[str] = []
    sink = logger.add(lambda message: seen.append(str(message)), level="WARNING")
    yield seen
    logger.remove(sink)


def _index_file(workspace: Path) -> Path:
    return workspace / ".agent" / "ralph-explore" / DEFAULT_INDEX_DB


def _build(workspace: Path) -> Path:
    store = ExploreStore(_index_file(workspace).parent)
    try:
        result = reindex(store, workspace, options=ReindexOptions(timeout_ms=5_000))
        assert result.status == "ok", result.error_summary
    finally:
        store.close()
    return _index_file(workspace)


def _empty(index_file: Path) -> None:
    index_file.write_bytes(b"")


def _garbage(index_file: Path) -> None:
    index_file.write_bytes(b"\x07garbage" * 900)


def _truncated(index_file: Path) -> None:
    index_file.write_bytes(index_file.read_bytes()[: PAGE_BYTES + 100])


def _wrong_schema_version(index_file: Path) -> None:
    with closing(sqlite3.connect(index_file)) as connection:
        connection.execute("UPDATE settings SET value = 'explore-v99' WHERE key = 'schema_version'")
        connection.commit()


def _wrong_columns(index_file: Path) -> None:
    index_file.unlink()
    with closing(sqlite3.connect(index_file)) as connection:
        connection.execute("CREATE TABLE symbols (other TEXT)")
        connection.commit()


def _old_extractor(index_file: Path) -> None:
    with closing(sqlite3.connect(index_file)) as connection:
        connection.execute("INSERT OR REPLACE INTO settings VALUES ('extractor_version', 'old')")
        connection.commit()


def _damage_every_page_but_the_first(index_file: Path) -> None:
    content = bytearray(index_file.read_bytes())
    content[PAGE_BYTES:] = b"\xff" * (len(content) - PAGE_BYTES)
    with index_file.open("r+b") as handle:
        handle.write(content)


def _open(workspace: Path) -> ExploreIndex:
    handle = open_explore_index(workspace)
    assert handle is not None
    return handle


def _call(workspace: Path, handle: ExploreIndex | None, tool: str, **params: object) -> ToolResult:
    session = AgentSession(
        session_id="s", run_id="r", drain="development", capabilities=set(CAPABILITIES)
    )
    session.explore_index = handle
    registry = build_ralph_tool_registry(session, FsWorkspace(workspace))
    result = registry.dispatch(tool, params)
    assert isinstance(result, ToolResult)
    return result


def _text(result: ToolResult) -> str:
    return str(result.content[0].text)


@pytest.mark.parametrize(
    "damage", [_empty, _garbage, _truncated, _wrong_schema_version, _wrong_columns, _old_extractor]
)
def test_a_damaged_index_file_is_replaced_and_queued_for_a_rebuild(
    workspace: Path, warnings: list[str], damage: Callable[[Path], None]
) -> None:
    index_file = _build(workspace)
    neighbour = index_file.with_name("index.sqlite")
    neighbour.write_bytes(b"another build's index")
    damage(index_file)

    handle = _open(workspace)
    try:
        assert handle.generation == 0
        assert recovery.pending_recovery_code(workspace) == "no_committed_generation"
        result = reindex(handle.store, workspace, options=ReindexOptions(timeout_ms=5_000))
        assert result.status == "ok", result.error_summary
        assert len(handle.store.find_symbols(name="hello_3")) == 1
    finally:
        handle.store.close()
        recovery.clear_pending_recovery()
    assert neighbour.read_bytes() == b"another build's index"
    assert len(warnings) == 1
    assert str(index_file) in warnings[0]
    assert "rebuilding" in warnings[0]


def test_an_agent_session_starts_with_a_damaged_index(workspace: Path) -> None:
    _garbage(_build(workspace))
    session_file = workspace / "session.json"
    session_file.write_text(json.dumps({"session_id": "s", "run_id": "r", "drain": "development"}))
    session = FileBackedSession(session_file, workspace_root=workspace)
    recovery.clear_pending_recovery()
    assert isinstance(session.explore_index, ExploreIndex)
    session.explore_index.store.close()


@pytest.mark.skipif(os.geteuid() == 0, reason="root can open every file")
@pytest.mark.parametrize("mode", [0o000, 0o400])
def test_an_index_without_permission_is_left_alone(
    workspace: Path, warnings: list[str], mode: int
) -> None:
    index_file = _build(workspace)
    before = index_file.read_bytes()
    index_file.chmod(mode)
    index_file.parent.chmod(0o500)
    try:
        assert open_explore_index(workspace) is None
        assert open_explore_index(workspace) is None
        found = _call(workspace, None, "search_files", pattern="m3.py")
    finally:
        index_file.parent.chmod(0o700)
        index_file.chmod(0o600)
    assert "m3.py" in _text(found)
    assert index_file.read_bytes() == before
    assert len(warnings) == 1
    assert str(index_file) in warnings[0]
    assert "reads the files directly" in warnings[0]


@pytest.mark.skipif(os.geteuid() == 0, reason="root can open every file")
def test_a_read_only_index_that_another_session_has_open_is_not_used(
    workspace: Path, warnings: list[str]
) -> None:
    index_file = _build(workspace)
    with closing(ExploreStore(index_file.parent)) as other_session:
        assert other_session.get_setting("current_generation") == "1"
        index_file.chmod(0o400)
        try:
            assert open_explore_index(workspace) is None
        finally:
            index_file.chmod(0o600)
    assert len(warnings) == 1
    assert str(index_file) in warnings[0]


def test_an_index_folder_that_cannot_be_made_only_costs_the_index(workspace: Path) -> None:
    (workspace / ".agent").write_text("a file, not a folder")
    assert open_explore_index(workspace) is None


def test_a_file_another_process_is_repairing_is_left_to_it(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    index_file = _build(workspace)
    _garbage(index_file)
    before = index_file.read_bytes()
    monkeypatch.setattr(
        "ralph.mcp.explore.index_guard.SystemClock.sleep", lambda _clock, _seconds: None
    )
    assert recovery.try_advisory_lock(workspace)
    try:
        assert open_explore_index(workspace) is None
    finally:
        recovery.release_advisory_lock()
    assert index_file.read_bytes() == before


def test_an_index_another_process_already_repaired_is_kept(workspace: Path) -> None:
    index_file = _build(workspace)
    inode = index_file.stat().st_ino
    assert repair_index(index_file.parent, sqlite3.DatabaseError("seen before the repair"))
    assert index_file.stat().st_ino == inode
    assert recovery.pending_recovery_code(workspace) is None


@pytest.mark.parametrize(
    ("tool", "params", "expected"),
    [
        ("read_file", {"path": "m3.py"}, "return 3"),
        ("search_files", {"pattern": "m3.py", "contains_symbol": "hello_3"}, "m3.py"),
        ("search_files", {"pattern": "m3.py", "return_evidence_ids": True}, "m3.py"),
        ("search_files", {"pattern": "m3.py", "changed_only": True}, "matches"),
        ("grep_files", {"pattern": "hello_3"}, "m3.py"),
        ("list_directory", {"path": ".", "include_symbols": True}, "m3.py"),
        ("directory_tree", {"path": ".", "include_symbols": True}, "m3.py"),
        ("ralph_graph", {"query_type": "neighbors", "target": "m3.py"}, "neighbors"),
        ("ralph_index_status", {}, "index"),
        ("write_file", {"path": "new.py", "content": "x = 1\n"}, "new.py"),
        (
            "edit_file",
            {"path": "m3.py", "edits": [{"oldText": "return 3", "newText": "return 33"}]},
            "applied",
        ),
    ],
)
def test_tools_work_when_the_index_breaks_during_the_session(
    workspace: Path, tool: str, params: dict[str, object], expected: str
) -> None:
    index_file = _build(workspace)
    handle = _open(workspace)
    _damage_every_page_but_the_first(index_file)
    try:
        result = _call(workspace, handle, tool, **params)
        assert result.is_error is False, _text(result)
        assert expected in _text(result)
        assert _call(workspace, handle, "read_file", path="m4.py").is_error is False
    finally:
        handle.store.close()
        recovery.clear_pending_recovery()


def test_a_refresh_replaces_an_index_that_broke_during_the_session(workspace: Path) -> None:
    index_file = _build(workspace)
    handle = _open(workspace)
    _damage_every_page_but_the_first(index_file)
    try:
        options = ReindexOptions(timeout_ms=5_000)
        assert reindex(handle.store, workspace, options=options).status == "failed"
        assert reindex(handle.store, workspace, options=options).status == "ok"
        assert len(handle.store.find_symbols(name="hello_3")) == 1
    finally:
        handle.store.close()
        recovery.clear_pending_recovery()


def test_a_write_succeeds_while_the_index_is_locked(workspace: Path) -> None:
    index_file = _build(workspace)
    store = ExploreStore(index_file.parent, busy_timeout_ms=1)
    handle = ExploreIndex(workspace_root=workspace, index_root=index_file.parent, store=store)
    before = index_file.stat().st_ino
    with closing(sqlite3.connect(index_file, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        result = _call(workspace, handle, "write_file", path="new.py", content="x = 1\n")
    store.close()
    assert result.is_error is False
    assert (workspace / "new.py").read_text() == "x = 1\n"
    assert index_file.stat().st_ino == before
    assert awareness_for_workspace(workspace).drain() == ["new.py"]


def test_graph_says_what_to_use_when_no_index_can_be_opened(workspace: Path) -> None:
    (workspace / ".agent").write_text("a file, not a folder")
    result = _call(workspace, None, "ralph_graph", query_type="neighbors", target="m3.py")
    assert result.is_error is True
    assert "grep_files" in _text(result)
