from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from ralph.config.mcp_models import McpConfig
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.server.runtime import (
    JsonRpcRequest,
    McpServer,
    ServerState,
    build_ralph_tool_registry,
)
from ralph.mcp.tools.bridge import tool_specs
from ralph.mcp.tools.coordination import InvalidParamsError, ToolResult
from ralph.mcp.tools.names import EXEC_TOOL, GREP_FILES_TOOL
from ralph.mcp.tools.workspace import WORKSPACE_READ_CAPABILITY, handle_grep_files
from ralph.workspace.fs import FsWorkspace
from tests._support.grep_text import grep_rows, grep_text
from tests.mock_session import MockSession

pytestmark = pytest.mark.timeout_seconds(5)

type FindRg = Callable[[], str | None]


def _no_rg() -> None:
    return None


def _installed_rg() -> str | None:
    return shutil.which("rg")


_ENGINES = [pytest.param(_no_rg, id="in-process")]
if _installed_rg() is not None:
    _ENGINES.append(pytest.param(_installed_rg, id="rg"))


@pytest.fixture(params=_ENGINES)
def engine(request: pytest.FixtureRequest) -> FindRg:
    selected: FindRg = request.param
    return selected


@pytest.fixture
def workspace(tmp_path: Path) -> FsWorkspace:
    for name in ("a/one.txt", "a/deep/two.txt", "b/three.txt", "c/four.txt"):
        file = tmp_path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("needle\n", encoding="utf-8")
    return FsWorkspace(tmp_path)


def _search(workspace: FsWorkspace, engine: FindRg, path: object, **params: object) -> ToolResult:
    return handle_grep_files(
        MockSession({WORKSPACE_READ_CAPABILITY}),
        workspace,
        {"pattern": "needle", "path": path, **params},
        find_rg=engine,
    )


def _files(result: ToolResult) -> list[object]:
    return [row["path"] for row in grep_rows(result)]


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (["a/one.txt", "b"], ["a/one.txt", "b/three.txt"]),
        (["c", "a/one.txt"], ["c/four.txt", "a/one.txt"]),
        (["a"], ["a/deep/two.txt", "a/one.txt"]),
        ('["a/one.txt", "b"]', ["a/one.txt", "b/three.txt"]),
    ],
)
def test_every_named_place_is_searched_in_the_given_order(
    workspace: FsWorkspace, engine: FindRg, path: object, expected: list[str]
) -> None:
    assert _files(_search(workspace, engine, path)) == expected


@pytest.mark.parametrize(
    "path", [["a", "a"], ["a", "a/one.txt"], ["a/one.txt", "a"], ["a/deep", "a", "./a/one.txt"]]
)
def test_a_place_inside_another_is_reported_once(
    workspace: FsWorkspace, engine: FindRg, path: list[str]
) -> None:
    found = _files(_search(workspace, engine, path))

    assert sorted(map(str, found)) == ["a/deep/two.txt", "a/one.txt"]


@pytest.mark.parametrize("name", ["[1]", "[id]", "[a, b]"])
def test_a_folder_name_in_brackets_is_no_list(
    workspace: FsWorkspace, engine: FindRg, tmp_path: Path, name: str
) -> None:
    (tmp_path / name).mkdir()
    (tmp_path / name / "page.txt").write_text("needle\n", encoding="utf-8")

    assert _files(_search(workspace, engine, name)) == [f"{name}/page.txt"]


def test_a_named_large_file_is_searched_beside_its_folder(
    workspace: FsWorkspace, engine: FindRg
) -> None:
    result = _search(workspace, engine, ["a", "a/one.txt"], max_file_bytes=3)

    assert _files(result) == ["a/one.txt"]


def test_the_limit_counts_the_matches_of_all_places(workspace: FsWorkspace, engine: FindRg) -> None:
    result = _search(workspace, engine, ["b", "c", "a"], limit=2)

    assert grep_text(result).startswith("TRUNCATED: only the first 2 matches")
    assert _files(result) == ["b/three.txt", "c/four.txt"]


@pytest.mark.parametrize("unusable", ["missing", "../outside", ".git"])
def test_an_unusable_place_in_a_list_is_named(
    workspace: FsWorkspace, engine: FindRg, unusable: str
) -> None:
    with pytest.raises(InvalidParamsError, match=f"'{unusable}'"):
        _search(workspace, engine, ["a", unusable])


def test_the_error_for_several_paths_in_one_text_says_to_pass_a_list(
    workspace: FsWorkspace, engine: FindRg
) -> None:
    with pytest.raises(InvalidParamsError, match=r"list.*include"):
        _search(workspace, engine, "a/one.txt b/three.txt")


@pytest.mark.parametrize("path", [[], [1], ["a", None], {"a": 1}])
def test_a_path_that_is_no_text_or_list_of_texts_is_refused(
    workspace: FsWorkspace, engine: FindRg, path: object
) -> None:
    with pytest.raises(InvalidParamsError, match="path"):
        _search(workspace, engine, path)


@pytest.mark.parametrize("name", ["path", "paths", "files"])
def test_an_agent_can_pass_a_list_of_places(workspace: FsWorkspace, name: str) -> None:
    session = AgentSession(
        session_id="session-1",
        run_id="run-1",
        drain="development",
        capabilities={WORKSPACE_READ_CAPABILITY},
    )
    server = McpServer(session, workspace, build_ralph_tool_registry(session, workspace))
    arguments = {"pattern": "needle", name: ["a/one.txt", "b"]}

    response, _state = server.handle_request(
        JsonRpcRequest(
            jsonrpc="2.0",
            method="tools/call",
            params={"name": GREP_FILES_TOOL, "arguments": arguments},
            msg_id=1,
        ),
        ServerState.RUNNING,
    )

    assert response is not None
    assert "2 matches in 2 files" in str(response.result)


def test_exec_points_to_the_search_tools_and_suggests_no_recursive_grep() -> None:
    spec = next(
        spec for spec in tool_specs(McpConfig()) if spec.metadata.definition.name == EXEC_TOOL
    )
    text = str(spec.metadata.definition.input_schema)

    assert "grep -r" not in text
    assert "grep_files" in text
    assert "search_files" in text
    assert "rg " in text
