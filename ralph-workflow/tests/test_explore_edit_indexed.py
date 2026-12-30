from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest

from ralph.mcp.explore.dirty_paths import build_sqlite_index_handle
from ralph.mcp.explore.pipeline import ReindexOptions, reindex
from ralph.mcp.explore.store import ExploreStore
from ralph.mcp.tools.bridge._specs_file_write import file_write_specs
from ralph.mcp.tools.workspace._write_handlers import handle_edit_file
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from ralph.mcp.tools.bridge._tool_spec import ToolSpec


pytestmark = pytest.mark.timeout_seconds(5)


class _FakeSession:
    def __init__(self, explore_index=None) -> None:
        self.explore_index = explore_index

    def check_capability(self, capability: str) -> dict[str, str]:
        return {"status": "approved", "capability": capability}

    def check_edit_area(self, path: str) -> dict[str, str]:
        return {"status": "approved", "path": path}


def _edit_spec() -> ToolSpec:
    for spec in file_write_specs():
        if spec.metadata.definition.name == "edit_file":
            return spec
    raise AssertionError("edit_file not in file_write_specs")


def _seed_workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "module.py").write_text(
        "def hello():\n    return 1\n\nclass Foo:\n    def bar(self):\n        return 2\n"
    )
    return workspace


def test_edit_file_accepts_only_prompt_exact_match_strategy_values() -> None:
    spec = _edit_spec()
    properties = spec.metadata.definition.input_schema.get("properties", {})
    enum_values = properties["match_strategy"]["enum"]
    assert enum_values == ["exact", "within_target", "all_in_target"]


def test_edit_file_schema_exposes_expected_content_hash_and_target() -> None:
    spec = _edit_spec()
    properties = spec.metadata.definition.input_schema.get("properties", {})
    for arg in (
        "expected_content_hash",
        "target",
        "match_strategy",
        "reindex",
        "impact_preview",
        "return_evidence_updates",
    ):
        assert arg in properties, f"{arg} missing from edit_file schema"
    assert properties["reindex"]["enum"] == ["auto", "skip", "changed_blocking"]


def test_edit_file_rejects_invalid_match_strategy(tmp_path: Path) -> None:
    workspace = _seed_workspace(tmp_path)
    from ralph.mcp.tools.coordination import InvalidParamsError

    session = _FakeSession()
    ws = MagicMock()
    ws.read.return_value = "def hello():\n    return 1\n"
    ws.write.return_value = None
    ws.is_path_git_tracked.return_value = False
    ws.absolute_path.return_value = str(workspace / "module.py")
    try:
        handle_edit_file(
            session,
            ws,
            {
                "path": "module.py",
                "edits": [{"oldText": "return 1", "newText": "return 2"}],
                "match_strategy": "fuzzy",
            },
        )
    except InvalidParamsError:
        return
    raise AssertionError("Expected InvalidParamsError")


def test_edit_file_rejects_expected_content_hash_mismatch_before_mutation(
    tmp_path: Path,
) -> None:
    workspace = _seed_workspace(tmp_path)
    session = _FakeSession()
    ws = MagicMock()
    original = "def hello():\n    return 1\n"
    ws.read.return_value = original
    ws.write.return_value = None
    ws.is_path_git_tracked.return_value = False
    ws.absolute_path.return_value = str(workspace / "module.py")
    bogus_hash = hashlib.sha256(b"different content").hexdigest()
    result = handle_edit_file(
        session,
        ws,
        {
            "path": "module.py",
            "edits": [{"oldText": "return 1", "newText": "return 2"}],
            "expected_content_hash": bogus_hash,
        },
    )
    assert result.is_error is True
    payload = json.loads(result.content[0].text)
    assert payload["status"] == "stale_evidence"
    assert payload["expected_content_hash"] == bogus_hash
    assert payload["reason"] == "content_changed"
    ws.write.assert_not_called()


def test_edit_file_target_symbol_returns_impact_preview_and_evidence_updates(
    tmp_path: Path,
) -> None:
    workspace = _seed_workspace(tmp_path)
    store = ExploreStore(tmp_path / ".agent" / "ralph-explore")
    try:
        reindex(store, workspace, options=ReindexOptions(timeout_ms=5000))
        session = _FakeSession(explore_index=build_sqlite_index_handle(store))
        hello_symbols = [sym for sym in store.iter_symbols() if sym.name == "hello"]
        assert len(hello_symbols) == 1
        sym = hello_symbols[0]
        mock_file_text = (workspace / "module.py").read_text(encoding="utf-8")
        ws = MagicMock()
        ws.read.return_value = mock_file_text
        ws.write.return_value = None
        ws.is_path_git_tracked.return_value = False
        ws.absolute_path.return_value = str(workspace / "module.py")
        preview_result = handle_edit_file(
            session,
            ws,
            {
                "path": "module.py",
                "edits": [{"oldText": "return 1", "newText": "return 2"}],
                "target": {"symbol": sym.qualified_name, "path": "module.py"},
                "match_strategy": "within_target",
                "dry_run": True,
                "impact_preview": True,
            },
        )
        preview_payload = json.loads(preview_result.content[0].text)
        assert preview_payload["status"] == "preview"
        assert "impact_preview" in preview_payload
        assert preview_payload["impact_preview"]["available"] is True

        apply_result = handle_edit_file(
            session,
            ws,
            {
                "path": "module.py",
                "edits": [{"oldText": "return 1", "newText": "return 2"}],
                "target": {"symbol": sym.qualified_name, "path": "module.py"},
                "match_strategy": "within_target",
                "return_evidence_updates": True,
            },
        )
        apply_payload = json.loads(apply_result.content[0].text)
        assert apply_payload["status"] == "applied"
        assert "evidence_updates" in apply_payload
        assert apply_payload["evidence_updates"]["dirty_path"] == "module.py"
        assert apply_payload["evidence_updates"]["is_stale"] is True
    finally:
        store.close()


def test_following_the_advice_for_a_target_that_is_not_found_applies_the_edit(
    tmp_path: Path,
) -> None:
    workspace = _seed_workspace(tmp_path)
    store = ExploreStore(tmp_path / ".agent" / "ralph-explore")
    try:
        session = _FakeSession(explore_index=build_sqlite_index_handle(store))
        params: dict[str, object] = {
            "path": "module.py",
            "edits": [{"oldText": "return 1", "newText": "return 3"}],
            "target": {"symbol": "nowhere"},
            "match_strategy": "within_target",
        }
        refused = handle_edit_file(session, FsWorkspace(workspace), params)
        advice = json.loads(refused.content[0].text)["advice"]
        dropped = advice.partition("without ")[2].partition(";")[0].split(" and ")
        followed = {name: value for name, value in params.items() if name not in dropped}
        handle_edit_file(session, FsWorkspace(workspace), followed)
    finally:
        store.close()

    assert "return 3" in (workspace / "module.py").read_text(encoding="utf-8")


def test_edit_file_legacy_oldtext_newtext_contract_still_works(tmp_path: Path) -> None:
    workspace = _seed_workspace(tmp_path)
    session = _FakeSession()
    ws = MagicMock()
    ws.read.return_value = "def hello():\n    return 1\n"
    ws.write.return_value = None
    ws.is_path_git_tracked.return_value = False
    ws.absolute_path.return_value = str(workspace / "module.py")
    result = handle_edit_file(
        session,
        ws,
        {
            "path": "module.py",
            "edits": [{"oldText": "return 1", "newText": "return 2"}],
        },
    )
    payload = json.loads(result.content[0].text)
    assert payload["status"] == "applied"
    assert "diff" in payload
    assert "bytes_written" in payload


def test_edit_file_ambiguous_symbol_target_returns_structured_error(
    tmp_path: Path,
) -> None:
    workspace = _seed_workspace(tmp_path)
    store = ExploreStore(tmp_path / ".agent" / "ralph-explore")
    try:
        reindex(store, workspace, options=ReindexOptions(timeout_ms=5000))
        session = _FakeSession(explore_index=build_sqlite_index_handle(store))
        ws = MagicMock()
        ws.read.return_value = "def hello():\n    return 1\n"
        ws.write.return_value = None
        ws.is_path_git_tracked.return_value = False
        ws.absolute_path.return_value = str(workspace / "module.py")
        result = handle_edit_file(
            session,
            ws,
            {
                "path": "module.py",
                "edits": [{"oldText": "return 1", "newText": "return 2"}],
                "target": {"symbol": "nonexistent_symbol"},
            },
        )
        assert result.is_error is True
        payload = json.loads(result.content[0].text)
        assert payload["status"] == "ambiguous_target"
        assert payload["reason"] == "target_unresolved"
        ws.write.assert_not_called()
    finally:
        store.close()


def test_edit_file_cross_file_evidence_target_is_rejected(tmp_path: Path) -> None:
    workspace = _seed_workspace(tmp_path)
    store = ExploreStore(tmp_path / ".agent" / "ralph-explore")
    try:
        reindex(store, workspace, options=ReindexOptions(timeout_ms=5000))
        from ralph.mcp.explore.store import (
            EvidenceRow,
            derive_evidence_id,
        )

        ev_id = derive_evidence_id(
            path="other_module.py",
            content_hash="any",
            start_line=1,
            end_line=2,
            kind="path",
            extractor_version="phase1-lexical-v1",
        )
        store.insert_evidence(
            EvidenceRow(
                evidence_id=ev_id,
                path="other_module.py",
                start_line=1,
                end_line=2,
                content_hash="any",
                generation=1,
                source_tool="test",
                evidence_kind="path",
                created_at=0.0,
                is_stale=False,
            )
        )
        session = _FakeSession(explore_index=build_sqlite_index_handle(store))
        ws = MagicMock()
        ws.read.return_value = "def hello():\n    return 1\n"
        ws.write.return_value = None
        ws.is_path_git_tracked.return_value = False
        ws.absolute_path.return_value = str(workspace / "module.py")
        result = handle_edit_file(
            session,
            ws,
            {
                "path": "module.py",
                "edits": [{"oldText": "return 1", "newText": "return 2"}],
                "target": {"evidence_id": ev_id},
            },
        )
        assert result.is_error is True
        payload = json.loads(result.content[0].text)
        assert payload["status"] == "ambiguous_target"
        assert payload["reason"] == "target_path_mismatch"
        assert payload["target_path"] == "other_module.py"
        assert payload["edit_path"] == "module.py"
        ws.write.assert_not_called()
    finally:
        store.close()


def test_edit_file_reindex_skip_still_marks_dirty(tmp_path: Path) -> None:
    workspace = _seed_workspace(tmp_path)
    store = ExploreStore(tmp_path / ".agent" / "ralph-explore")
    try:
        session = _FakeSession(explore_index=build_sqlite_index_handle(store))
        ws = MagicMock()
        ws.read.return_value = "def hello():\n    return 1\n"
        ws.write.return_value = None
        ws.is_path_git_tracked.return_value = False
        ws.absolute_path.return_value = str(workspace / "module.py")
        handle_edit_file(
            session,
            ws,
            {
                "path": "module.py",
                "edits": [{"oldText": "return 1", "newText": "return 2"}],
                "reindex": "skip",
            },
        )
        assert store.peek_dirty_paths() == ["module.py"]
    finally:
        store.close()


def test_edit_file_stale_target_hash_fails_closed_before_mutation(tmp_path: Path) -> None:
    workspace = _seed_workspace(tmp_path)
    store = ExploreStore(tmp_path / ".agent" / "ralph-explore")
    try:
        reindex(store, workspace, options=ReindexOptions(timeout_ms=5000))
        hello_rows = [sym for sym in store.iter_symbols() if sym.name == "hello"]
        assert len(hello_rows) == 1
        original_file = (
            "def hello():\n    return 1\n\nclass Foo:\n    def bar(self):\n        return 2\n"
        )
        ws = MagicMock()
        mutated_file = "def hello():\n    return 99\n"
        ws.read.return_value = mutated_file
        ws.is_path_git_tracked.return_value = False
        ws.absolute_path.return_value = str(workspace / "module.py")
        session = _FakeSession(explore_index=build_sqlite_index_handle(store))
        result = handle_edit_file(
            session,
            ws,
            {
                "path": "module.py",
                "edits": [{"oldText": "return 99", "newText": "return 100"}],
                "target": {
                    "symbol": hello_rows[0].qualified_name,
                    "path": "module.py",
                },
                "match_strategy": "within_target",
            },
        )
        assert result.is_error is True
        payload = json.loads(result.content[0].text)
        assert payload["status"] == "stale_evidence"
        assert payload["path"] == "module.py"
        assert payload["reason"] == "content_changed"
        ws.write.assert_not_called()
        del original_file
    finally:
        store.close()


def test_edit_file_all_in_target_boundary_uses_old_text_length(tmp_path: Path) -> None:
    workspace = _seed_workspace(tmp_path)
    store = ExploreStore(tmp_path / ".agent" / "ralph-explore")
    try:
        reindex(store, workspace, options=ReindexOptions(timeout_ms=5000))
        hello_rows = [sym for sym in store.iter_symbols() if sym.name == "hello"]
        assert len(hello_rows) == 1
        file_text = (
            "def hello():\n    return 1\n\nclass Foo:\n    def bar(self):\n        return 2\n"
        )
        ws = MagicMock()
        ws.read.return_value = file_text
        ws.is_path_git_tracked.return_value = False
        ws.absolute_path.return_value = str(workspace / "module.py")
        session = _FakeSession(explore_index=build_sqlite_index_handle(store))
        result = handle_edit_file(
            session,
            ws,
            {
                "path": "module.py",
                "edits": [
                    {
                        "oldText": "    return 1\n\nclass Foo:",
                        "newText": "    return 42",
                    }
                ],
                "target": {
                    "symbol": hello_rows[0].qualified_name,
                    "path": "module.py",
                },
                "match_strategy": "all_in_target",
            },
        )
        assert result.is_error is True
        payload = json.loads(result.content[0].text)
        assert payload["status"] == "ambiguous_target"
        assert payload["reason"] == "match_strategy_all_in_target_violation"
        ws.write.assert_not_called()
    finally:
        store.close()


def test_edit_file_rejects_empty_oldtext_before_matching(tmp_path: Path) -> None:
    workspace = _seed_workspace(tmp_path)
    from ralph.mcp.tools.coordination import InvalidParamsError

    ws = MagicMock()
    ws.read.return_value = "def hello():\n    return 1\n"
    ws.absolute_path.return_value = str(workspace / "module.py")
    try:
        handle_edit_file(
            _FakeSession(),
            ws,
            {
                "path": "module.py",
                "edits": [{"oldText": "", "newText": "replacement"}],
            },
        )
    except InvalidParamsError:
        return
    raise AssertionError("Expected InvalidParamsError for empty oldText")
