from __future__ import annotations

import json
from pathlib import Path

from ralph.mcp.explore.handlers import ExploreIndex
from ralph.mcp.explore.pipeline import ReindexOptions, reindex
from ralph.mcp.explore.serving import (
    DEFAULT_STALENESS_THRESHOLD,
    serving_metadata,
)
from ralph.mcp.explore.store import ExploreStore
from ralph.mcp.tools.workspace._grep_handlers import handle_grep_files
from tests._support.grep_text import grep_rows

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_staleness_probe_default_threshold_is_5_percent": (
        "staleness_probe is removed because no tool calls it; the threshold is pinned on the "
        "staleness block that tools return"
    ),
    "test_staleness_probe_no_handle_is_not_stale": (
        "staleness_probe is removed because no tool calls it; the threshold is pinned on the "
        "staleness block that tools return"
    ),
    "test_staleness_probe_fresh_index_is_not_stale": (
        "staleness_probe is removed because no tool calls it; the threshold is pinned on the "
        "staleness block that tools return"
    ),
    "test_staleness_probe_dirty_path_falls_through": (
        "staleness_probe is removed because no tool calls it; the threshold is pinned on the "
        "staleness block that tools return"
    ),
    "test_staleness_probe_custom_threshold": (
        "staleness_probe is removed because no tool calls it; the threshold is pinned on the "
        "staleness block that tools return"
    ),
    "test_grep_files_falls_through_when_stale": (
        "grep_files reads the files and never the index, so staleness changes nothing and use_index is gone"
    ),
    "test_grep_files_use_index_always_returns_structured_error_when_stale": (
        "grep_files reads the files and never the index, so staleness changes nothing and use_index is gone"
    ),
}


class _FakeSession:
    session_id = "freshness-guard"
    run_id = "freshness-guard"
    broker_secret: str | None = None

    def __init__(self, explore_index=None) -> None:
        self.explore_index = explore_index

    def check_capability(self, capability: str):
        return {"status": "approved", "capability": capability}

    def check_edit_area(self, path: str):
        return {"status": "approved", "path": path}


class _Workspace:
    def __init__(self, root: Path) -> None:
        self.root = root

    def allowed_roots(self) -> list[str]:
        return [str(self.root)]

    def read(self, path: str) -> str:
        return (self.root / path).read_text()

    def stat(self, path: str):
        target = self.root / path
        if target.is_dir():
            return {"type": "dir", "size_bytes": 0}
        if target.exists():
            return {"type": "file", "size_bytes": target.stat().st_size}
        return {"type": "missing", "size_bytes": 0}

    def iter_files(self, base: str = ""):
        base_path = self.root / base if base else self.root
        for path in base_path.rglob("*"):
            if path.is_file():
                yield str(path.relative_to(self.root))

    def list_dir(self, base: str):
        target = self.root / base if base else self.root
        return [p.name for p in target.iterdir()]


def _seed_workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "hello.py").write_text("def hello():\n    return 'world'\n")
    (workspace / "goodbye.py").write_text("def goodbye():\n    return 'farewell'\n")
    return workspace


def _decode(result) -> dict:
    return json.loads(result.content[0].text)


def _attach_session(store: ExploreStore, workspace: Path) -> _FakeSession:
    handle = ExploreIndex(
        workspace_root=workspace,
        index_root=store.db_path.parent,
        store=store,
        generation=1,
    )
    return _FakeSession(handle)


def test_the_staleness_block_warns_above_five_percent(tmp_path: Path) -> None:
    store = ExploreStore(tmp_path / ".agent" / "ralph-explore")
    try:
        workspace = tmp_path / "ws"
        workspace.mkdir()
        for number in range(20):
            (workspace / f"module_{number}.py").write_text(f"value = {number}\n")
        reindex(store, workspace, options=ReindexOptions(timeout_ms=5000))
        session = _attach_session(store, workspace)

        store.mark_dirty("module_0.py", reason="test_extern", source_tool="test")
        at_threshold = serving_metadata(session, index_used=True, fallback_reason=None)
        store.mark_dirty("module_1.py", reason="test_extern", source_tool="test")
        above_threshold = serving_metadata(session, index_used=True, fallback_reason=None)
    finally:
        store.close()

    assert DEFAULT_STALENESS_THRESHOLD == 0.05
    assert at_threshold["index_staleness"]["recovery_willfallback"] is False
    assert above_threshold["index_staleness"]["recovery_willfallback"] is True


def test_grep_files_finds_matches_when_the_index_is_stale(tmp_path: Path) -> None:
    workspace = _seed_workspace(tmp_path)
    store = ExploreStore(tmp_path / ".agent" / "ralph-explore")
    try:
        reindex(store, workspace, options=ReindexOptions(timeout_ms=5000))
        session = _attach_session(store, workspace)
        store.mark_dirty("hello.py", reason="test_extern", source_tool="test")
        result = handle_grep_files(
            session,
            _Workspace(workspace),
            {
                "pattern": "hello",
                "path": ".",
                "regex": False,
                "case_sensitive": False,
            },
        )
        assert [row["path"] for row in grep_rows(result)] == ["hello.py"]
    finally:
        store.close()
