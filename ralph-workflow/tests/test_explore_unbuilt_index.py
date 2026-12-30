from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.explore import recovery
from ralph.mcp.explore.handlers import ExploreIndex, open_explore_index
from ralph.mcp.explore.pipeline import ReindexOptions, reindex
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.tools.bridge import build_ralph_tool_registry
from ralph.mcp.tools.tool_result import ToolResult
from ralph.workspace.fs import FsWorkspace
from tests._support.typed_accessors import must_dict_list, must_mapping, must_object_list, must_text

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from pathlib import Path

pytestmark = [pytest.mark.timeout_seconds(5), pytest.mark.subprocess_e2e]


@pytest.fixture
def workspace(tmp_path: Path) -> Iterator[Path]:
    root = tmp_path / "ws"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("def start():\n    return 1\n")
    (root / "src" / "use.py").write_text("from app import start\n")
    (root / "src" / "other.py").write_text("def started():\n    return 2\n")
    (root / "src" / "engine.ts").write_text("export function launch() {}\n")
    yield root
    recovery.clear_pending_recovery()


def _open(workspace: Path, *, build: bool) -> ExploreIndex:
    handle = open_explore_index(workspace)
    assert handle is not None
    if build:
        result = reindex(handle.store, workspace, options=ReindexOptions(timeout_ms=5_000))
        assert result.status == "ok", result.error_summary
    return handle


def _call(
    workspace: Path, handle: ExploreIndex | None, tool: str, **params: object
) -> tuple[bool, dict[str, object]]:
    session = AgentSession(
        session_id="s",
        run_id="r",
        drain="development",
        capabilities={
            "WorkspaceRead",
            "WorkspaceMetadataRead",
            "WorkspaceEdit",
            "WorkspaceWriteTracked",
            "WorkspaceWriteEphemeral",
        },
    )
    session.explore_index = handle
    registry = build_ralph_tool_registry(session, FsWorkspace(workspace))
    result = registry.dispatch(tool, params)
    assert isinstance(result, ToolResult)
    text = must_text(result.content[0])
    if not text.startswith("{"):
        return bool(result.is_error), {"text": text}
    parsed: object = json.loads(text)
    return bool(result.is_error), dict(must_mapping(parsed))


def _find(workspace: Path, handle: ExploreIndex | None, symbol: str) -> dict[str, object]:
    _error, answer = _call(
        workspace, handle, "search_files", pattern="**/*", contains_symbol=symbol
    )
    return answer


def test_a_symbol_is_found_before_the_index_is_built(workspace: Path) -> None:
    handle = _open(workspace, build=False)
    answer = _find(workspace, handle, "start")
    assert answer["matches"] == ["src/app.py", "src/use.py"]
    assert answer["contains_symbol_note"] == "index_not_built"
    assert answer["index_used"] is False
    assert answer["fallback_reason"] == "no_committed_generation"
    assert "grep_files" in str(answer["advice"])
    assert recovery.pending_recovery_code(workspace) == "no_committed_generation"
    handle.store.close()


def test_a_symbol_is_found_without_any_index(workspace: Path) -> None:
    assert _find(workspace, None, "start")["matches"] == ["src/app.py", "src/use.py"]


def test_a_built_index_names_the_defining_file(workspace: Path) -> None:
    handle = _open(workspace, build=True)
    answer = _find(workspace, handle, "start")
    assert answer["matches"] == ["src/app.py"]
    assert answer["contains_symbol_note"] is None
    assert answer["index_used"] is True
    handle.store.close()


def test_a_symbol_in_a_language_the_index_does_not_know_is_found(workspace: Path) -> None:
    handle = _open(workspace, build=True)
    answer = _find(workspace, handle, "launch")
    assert answer["matches"] == ["src/engine.ts"]
    assert answer["contains_symbol_note"] == "no_matching_symbol"
    handle.store.close()


def test_a_name_that_is_nowhere_gives_no_files(workspace: Path) -> None:
    handle = _open(workspace, build=True)
    answer = _find(workspace, handle, "nowhere")
    assert answer["matches"] == []
    assert "None of the searched files contains 'nowhere'" in str(answer["advice"])
    handle.store.close()


def test_files_that_were_not_searched_are_named(workspace: Path) -> None:
    handle = _open(workspace, build=True)
    for number in range(5):
        (workspace / "src" / f"big{number}.ts").write_text("function hidden() {}\n" * 50_000)
    locked = workspace / "src" / "locked.ts"
    locked.write_text("function hidden() {}\n")
    locked.chmod(0)
    advice = str(_find(workspace, handle, "hidden")["advice"])
    assert "6 files were not searched" in advice
    assert "src/big0.ts" in advice
    assert "and 3 more" in advice
    assert "No file" not in advice
    handle.store.close()


def test_skipped_files_are_named_next_to_matches(workspace: Path) -> None:
    (workspace / "src" / "big.ts").write_text("function start() {}\n" * 60_000)
    answer = _find(workspace, None, "start")
    assert answer["matches"] == ["src/app.py", "src/use.py"]
    assert "1 file was not searched" in str(answer["advice"])


def test_only_skipped_files_that_the_pattern_selects_are_named(workspace: Path) -> None:
    (workspace / "src" / "big.ts").write_text("function hidden() {}\n" * 60_000)
    _error, answer = _call(
        workspace, None, "search_files", pattern="**/*.py", contains_symbol="hidden"
    )
    assert "not searched" not in str(answer["advice"])


def test_a_stale_index_also_finds_the_symbol_in_changed_files(workspace: Path) -> None:
    handle = _open(workspace, build=True)
    (workspace / "src" / "other.py").write_text("def start():\n    return 2\n")
    handle.store.mark_dirty("src/other.py", reason="mutated", source_tool="edit_file")
    answer = _find(workspace, handle, "start")
    assert answer["matches"] == ["src/app.py", "src/other.py"]
    assert answer["contains_symbol_note"] == "index_stale"
    handle.store.close()


def test_the_limit_counts_only_files_with_the_symbol(workspace: Path) -> None:
    handle = _open(workspace, build=True)
    _error, answer = _call(
        workspace, handle, "search_files", pattern="**/*", contains_symbol="started", limit=1
    )
    assert answer["matches"] == ["src/other.py"]
    assert answer["truncated"] is False
    handle.store.close()


@pytest.mark.parametrize("build", [False, True])
def test_changed_only_lists_what_git_reports(workspace: Path, build: bool) -> None:
    project = workspace / "src"
    for command in (
        ["init", "-q"],
        ["add", "src/app.py", "src/use.py"],
        ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x"],
    ):
        subprocess.run(["git", *command], cwd=workspace, check=True)
    (workspace / ".git" / "info" / "exclude").write_text(".agent/\n")
    (project / "app.py").write_text("changed = 1\n")
    handle = _open(project, build=build)
    _error, answer = _call(project, handle, "search_files", pattern="*.*", changed_only=True)
    assert answer["matches"] == ["app.py", "engine.ts", "other.py"]
    _error, listing = _call(workspace, handle, "list_directory", path=".", changed_only=True)
    entries = must_dict_list(listing["entries"])
    assert [entry["name"] for entry in entries] == ["src"]
    _error, answer = _call(workspace, handle, "directory_tree", path="src", changed_only=True)
    children = must_dict_list(must_mapping(answer["tree"])["children"])
    assert [child["name"] for child in children] == ["app.py", "engine.ts", "other.py"]
    handle.store.close()
    recovery.clear_pending_recovery()


@pytest.mark.parametrize("tool", ["list_directory", "directory_tree"])
def test_unknown_symbols_are_null_and_not_zero(workspace: Path, tool: str) -> None:
    def _by_name(build: bool) -> tuple[dict[str, object], dict[str, Mapping[str, object]]]:
        handle = _open(workspace, build=build)
        _error, answer = _call(
            workspace, handle, tool, path="src", include_counts=True, include_symbols=True
        )
        handle.store.close()
        listed = (
            answer["entries"]
            if tool == "list_directory"
            else must_mapping(answer["tree"])["children"]
        )
        entries = must_dict_list(listed)
        return answer, {str(entry["name"]): entry for entry in entries}

    answer, unbuilt = _by_name(build=False)
    assert unbuilt["app.py"]["symbols"] is None
    assert unbuilt["app.py"]["counts"] == {"symbols": None}
    assert "being built" in str(answer["symbols_note"])
    assert answer["index_used"] is False

    answer, built = _by_name(build=True)
    assert built["app.py"]["counts"] != {"symbols": None}
    assert built["app.py"]["symbols"]
    assert built["engine.ts"]["symbols"] is None
    assert "Python and Markdown" in str(answer["symbols_note"])


def test_a_shortened_listing_says_so(workspace: Path) -> None:
    handle = _open(workspace, build=True)
    _error, answer = _call(
        workspace, handle, "list_directory", path="src", view="compact", limit_children=1
    )
    assert len(must_object_list(answer["entries"])) == 1
    assert answer["truncated"] is True
    handle.store.close()


@pytest.mark.parametrize("tool", ["list_directory", "directory_tree"])
def test_use_index_always_is_refused_until_the_index_is_built(workspace: Path, tool: str) -> None:
    handle = _open(workspace, build=False)
    failed, answer = _call(workspace, handle, tool, path="src", use_index="always")
    assert failed is True
    assert answer["reason"] == "index_not_built"
    handle.store.close()


def test_read_by_symbol_says_that_the_index_is_not_built(workspace: Path) -> None:
    handle = _open(workspace, build=False)
    failed, answer = _call(workspace, handle, "read_file", symbol="start")
    assert failed is True
    assert answer["reason"] == "index_not_built"
    assert "grep_files" in str(answer["advice"])
    _failed, span = _call(workspace, handle, "read_file", span_id="gone")
    assert "being built" in str(span["advice"])
    _failed, evidence = _call(workspace, handle, "read_file", evidence_id="gone")
    assert "being built" in str(evidence["text"])
    handle.store.close()


@pytest.mark.parametrize(
    ("build", "expected"), [(False, "proves nothing"), (True, "does not prove")]
)
def test_graph_does_not_claim_that_nothing_exists(
    workspace: Path, build: bool, expected: str
) -> None:
    handle = _open(workspace, build=build)
    _error, answer = _call(
        workspace, handle, "ralph_graph", query_type="neighbors", target="launch"
    )
    assert answer["nodes"] == []
    assert expected in str(answer["advice"])
    assert "grep_files" in str(answer["advice"])
    assert answer["index_used"] is build
    handle.store.close()


@pytest.mark.parametrize(
    ("query_type", "target", "answered"),
    [("neighbors", "src/app.py", "edges"), ("hubs", "", "nodes")],
)
def test_graph_gives_no_advice_with_an_answer(
    workspace: Path, query_type: str, target: str, answered: str
) -> None:
    handle = _open(workspace, build=True)
    _error, answer = _call(workspace, handle, "ralph_graph", query_type=query_type, target=target)
    assert answer[answered]
    assert "advice" not in answer
    handle.store.close()


def test_edit_by_symbol_says_that_the_index_is_not_built(workspace: Path) -> None:
    handle = _open(workspace, build=False)
    failed, answer = _call(
        workspace,
        handle,
        "edit_file",
        path="src/app.py",
        edits=[{"oldText": "return 1", "newText": "return 3"}],
        target={"symbol": "start"},
    )
    assert failed is True
    assert answer["reason"] == "index_not_built"
    assert "without target" in str(answer["advice"])
    handle.store.close()


def test_status_follows_an_index_that_was_built_in_the_background(workspace: Path) -> None:
    handle = _open(workspace, build=False)
    other = _open(workspace, build=True)
    other.store.close()
    _error, answer = _call(workspace, handle, "ralph_index_status")
    assert answer["index_exists"] is True
    assert answer["cold_index_required"] is False
    handle.store.close()
