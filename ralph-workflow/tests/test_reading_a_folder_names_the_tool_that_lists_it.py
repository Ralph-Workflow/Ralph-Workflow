from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.tools.bridge import ToolBridge, build_ralph_tool_registry
from ralph.mcp.tools.invalid_params_error import InvalidParamsError
from ralph.mcp.tools.tool_result import ToolResult
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from pathlib import Path


def _tools(root: Path) -> ToolBridge:
    (root / "docs").mkdir()
    (root / "a.txt").write_text("text", encoding="utf-8")
    session = AgentSession(
        session_id="s", run_id="r", drain="development", capabilities={"WorkspaceRead"}
    )
    return build_ralph_tool_registry(session, FsWorkspace(root))


@pytest.mark.parametrize(
    "window",
    [
        {},
        {"head": 5},
        {"tail": 5},
        {"line_start": 1, "line_end": 5},
        {"offset": 5, "limit": 5},
        {"expected_content_hash": "x"},
    ],
)
def test_a_folder_is_called_a_folder(tmp_path: Path, window: dict[str, object]) -> None:
    with pytest.raises(InvalidParamsError) as refused:
        _tools(tmp_path).dispatch("read_file", {"path": "docs", **window})

    assert "'docs' is a folder" in str(refused.value)
    assert "list_directory" in str(refused.value)
    assert "not found" not in str(refused.value)


def test_a_folder_among_several_files_does_not_stop_the_others(tmp_path: Path) -> None:
    result = _tools(tmp_path).dispatch(
        "read_multiple_files", {"items": [{"path": "docs"}, {"path": "a.txt"}]}
    )

    assert isinstance(result, ToolResult)
    [folder, file] = json.loads(result.content[0].text)["files"]
    assert "'docs' is a folder" in folder["error"]
    assert file["content"] == "text"
