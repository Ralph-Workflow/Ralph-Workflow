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

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_an_unusable_place_in_a_list_is_named": (
        "one missing path in a list no longer stops the search of the others, so the missing "
        "case moved to test_a_missing_place_does_not_stop_the_search_of_the_others; paths "
        "outside the workspace and version-control metadata are still refused as a whole"
    ),
}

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


@pytest.mark.parametrize("unusable", ["../outside", "../outside/missing", ".git"])
def test_an_unusable_place_in_a_list_is_named(
    workspace: FsWorkspace, engine: FindRg, unusable: str
) -> None:
    with pytest.raises(InvalidParamsError, match=f"'{unusable}'"):
        _search(workspace, engine, ["missing", "a", unusable])


def test_a_missing_place_does_not_stop_the_search_of_the_others(
    workspace: FsWorkspace, engine: FindRg
) -> None:
    result = _search(workspace, engine, ["b/tree.txt", "a/one.txt", "gone/x", "gone/x"])

    assert grep_text(result).split("\n")[:2] == [
        "NOT SEARCHED, these paths do not exist: 'b/tree.txt' (similar: 'b/three.txt'), 'gone/x'",
        "1 matches in 1 files",
    ]
    assert _files(result) == ["a/one.txt"]


def test_no_match_beside_a_missing_place_speaks_only_of_the_searched_ones(
    workspace: FsWorkspace, engine: FindRg
) -> None:
    text = grep_text(_search(workspace, engine, ["a", "gone"], pattern="absent"))

    assert text.startswith("NOT SEARCHED, these paths do not exist: 'gone'\n")
    assert "No matches in the paths that exist." in text


@pytest.mark.parametrize(
    ("path", "named"),
    [
        ("b/tree.txt", r"Path 'b/tree.txt' \(similar: 'b/three.txt'\) does not exist"),
        (["gone", "lost"], "Paths 'gone', 'lost' do not exist"),
    ],
)
def test_a_search_without_any_existing_place_is_an_error(
    workspace: FsWorkspace, engine: FindRg, path: object, named: str
) -> None:
    with pytest.raises(InvalidParamsError, match=named):
        _search(workspace, engine, path)


def test_the_error_for_several_paths_in_one_text_says_to_pass_a_list(
    workspace: FsWorkspace, engine: FindRg
) -> None:
    with pytest.raises(InvalidParamsError, match=r"list.*include"):
        _search(workspace, engine, "a/one.txt b/three.txt")


def test_a_similar_name_is_never_one_that_would_be_refused(tmp_path: Path) -> None:
    root = tmp_path / "project"
    (root / ".git").mkdir(parents=True)
    (tmp_path / "secret-1").mkdir()
    workspace = FsWorkspace(root, allowed_roots=[root, tmp_path / "secret-2"])

    with pytest.raises(InvalidParamsError) as refused:
        _search(workspace, _no_rg, [".github", str(tmp_path / "secret-2")])

    assert "(similar:" not in str(refused.value)


def test_a_similar_name_exists_at_the_path_that_is_shown(tmp_path: Path) -> None:
    (tmp_path / "d").mkdir()
    (tmp_path / "e").mkdir()
    (tmp_path / "e" / "goner").touch()
    (tmp_path / "d" / "lnk").symlink_to("../e/gone")
    (tmp_path / "loop").symlink_to("loop")

    with pytest.raises(InvalidParamsError) as refused:
        _search(FsWorkspace(tmp_path), _no_rg, ["d/lnk", "d/link", "loop"])

    assert "(similar:" not in str(refused.value)


def test_similar_names_are_looked_up_for_the_first_missing_places_only(
    workspace: FsWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    listed: list[str] = []
    list_dir = workspace.list_dir

    def counted(path: str) -> list[str]:
        listed.append(path)
        return list_dir(path)

    monkeypatch.setattr(workspace, "list_dir", counted)

    with pytest.raises(InvalidParamsError) as refused:
        _search(workspace, _no_rg, [f"b/thre{number}.txt" for number in range(20)])

    assert str(refused.value).count("(similar: 'b/three.txt')") == 3
    assert "'b/thre19.txt'" in str(refused.value)
    assert len(listed) == 1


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
