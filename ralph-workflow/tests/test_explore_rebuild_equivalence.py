from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.explore.dirty_paths import build_sqlite_index_handle
from ralph.mcp.explore.pipeline import ReindexOptions, reindex
from ralph.mcp.explore.store import ExploreStore
from ralph.mcp.tools.workspace._grep_handlers import handle_grep_files
from ralph.mcp.tools.workspace._read_handlers import handle_search_files
from tests._support.grep_text import grep_rows

if TYPE_CHECKING:
    from ralph.mcp.tools.tool_result import ToolResult

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "_capture_grep_spans": ("grep_files returns text, so the helper parses rows instead of JSON"),
}

_SENTINEL = "rebuild_equivalence_sentinel"


class _FakeSession:
    def __init__(self, explore_index: object | None = None) -> None:
        self.explore_index = explore_index

    def check_capability(self, capability: str) -> dict[str, str]:
        return {"status": "approved", "capability": capability}

    def check_edit_area(self, path: str) -> dict[str, str]:
        return {"status": "approved", "path": path}


class _Workspace:
    def __init__(self, root: Path) -> None:
        self.root = root

    def allowed_roots(self) -> list[str]:
        return [str(self.root)]

    def read(self, path: str) -> str:
        return (self.root / path).read_text()

    def iter_files(self, base: str) -> object:
        base_path = self.root / base if base else self.root
        return (str(path.relative_to(self.root)) for path in base_path.rglob("*") if path.is_file())


def _decode(result: ToolResult) -> dict[str, object]:
    return json.loads(result.content[0].text)


def _seed_corpus(tmp_path: Path) -> Path:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    files: dict[str, str] = {
        "a.py": f"{_SENTINEL} = 1\ndef fn_a():\n    return 1\n",
        "B.py": f"{_SENTINEL} = 2\ndef fn_B():\n    return 2\n",
        "CamelCase.py": f"{_SENTINEL} = 3\ndef fnCamel():\n    return 3\n",
        "snake_case.py": f"{_SENTINEL} = 4\ndef fn_snake():\n    return 4\n",
        "dotted.name.py": f"{_SENTINEL} = 5\ndef fn_dotted():\n    return 5\n",
        "UPPER.py": f"{_SENTINEL} = 6\ndef fn_UPPER():\n    return 6\n",
        "pkg/__init__.py": f"{_SENTINEL} = 7\n",
        "pkg/module.py": f"{_SENTINEL} = 8\ndef fn_pkg_module():\n    return 8\n",
        "pkg/Nested.py": f"{_SENTINEL} = 9\ndef fn_nested():\n    return 9\n",
        "pkg/sub/__init__.py": f"{_SENTINEL} = 10\n",
        "pkg/sub/leaf.py": f"{_SENTINEL} = 11\ndef fn_leaf():\n    return 11\n",
        "z.py": f"{_SENTINEL} = 12\ndef fn_z():\n    return 12\n",
    }
    for rel_path, content in files.items():
        target = workspace / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    return workspace


def _capture_search_paths(session: _FakeSession, ws: _Workspace) -> set[str]:
    result = handle_search_files(
        session,
        ws,
        {"pattern": "**/*.py", "path": ".", "ranked": True},
    )
    payload = _decode(result)
    matches = payload["matches"]
    assert isinstance(matches, list)
    return {str(p) for p in matches}


def _capture_grep_spans(session: _FakeSession, ws: _Workspace) -> set[tuple[str, int]]:
    result = handle_grep_files(
        session,
        ws,
        {"pattern": _SENTINEL, "path": ".", "regex": False, "case_sensitive": True},
    )
    return {(str(row["path"]), int(str(row["line"]))) for row in grep_rows(result)}


@pytest.mark.timeout_seconds(5)
def test_wipe_and_rebuild_produces_equivalent_search_results(
    tmp_path: Path,
) -> None:
    workspace = _seed_corpus(tmp_path)
    store_dir = tmp_path / ".agent" / "ralph-explore"

    store = ExploreStore(store_dir)
    try:
        first = reindex(store, workspace, options=ReindexOptions(timeout_ms=5000))
        assert first.status == "ok", first.error_summary
        assert first.parse_count >= 8

        session = _FakeSession(explore_index=build_sqlite_index_handle(store))
        ws = _Workspace(workspace)

        search_paths_before = _capture_search_paths(session, ws)
        grep_spans_before = _capture_grep_spans(session, ws)
    finally:
        store.close()

    assert len(search_paths_before) >= 8
    assert len(grep_spans_before) >= 8

    shutil.rmtree(store_dir)
    store = ExploreStore(store_dir)
    try:
        rebuilt = reindex(
            store,
            workspace,
            options=ReindexOptions(mode="full", timeout_ms=5000),
        )
        assert rebuilt.status == "ok", rebuilt.error_summary
        assert rebuilt.parse_count >= 8

        session = _FakeSession(explore_index=build_sqlite_index_handle(store))
        ws = _Workspace(workspace)

        search_paths_after = _capture_search_paths(session, ws)
        grep_spans_after = _capture_grep_spans(session, ws)
    finally:
        store.close()

    assert search_paths_before == search_paths_after
    assert grep_spans_before == grep_spans_after
