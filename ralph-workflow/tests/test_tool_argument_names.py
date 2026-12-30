from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.tools.bridge import (
    ToolBridge,
    ToolDefinition,
    ToolMetadata,
    build_ralph_tool_registry,
)
from ralph.mcp.tools.invalid_params_error import InvalidParamsError
from ralph.mcp.tools.tool_result import ToolResult
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from pathlib import Path


def _bridge(root: Path) -> ToolBridge:
    session = AgentSession(
        session_id="s",
        run_id="r",
        drain="development",
        capabilities={"WorkspaceRead", "WorkspaceEdit", "WorkspaceWriteTracked"},
    )
    return build_ralph_tool_registry(session, FsWorkspace(root))


def _text(result: object) -> str:
    assert isinstance(result, ToolResult)
    return str(result.content[0].text)


class _Recorder:
    def __init__(self) -> None:
        self.params: dict[str, object] = {}

    def __call__(self, _session: object, _workspace: object, params: dict[str, object]) -> str:
        self.params = params
        return "ok"


def _received(
    root: Path, tool: str, params: dict[str, object], *, capability: str = "WorkspaceRead"
) -> dict[str, object]:
    schema = _bridge(root).get(tool).metadata.definition.input_schema
    recorder = _Recorder()
    bridge = ToolBridge()
    bridge.register(
        ToolMetadata(
            definition=ToolDefinition(name=tool, description="", input_schema=schema),
            required_capability=capability,
        ),
        recorder,
    )
    bridge.dispatch(tool, params)
    return recorder.params


@pytest.mark.parametrize(
    ("tool", "given", "meant"),
    [
        ("read_file", {"Path": "a"}, {"path": "a"}),
        ("read_file", {"filePath": "a"}, {"path": "a"}),
        (
            "read_file",
            {"file_path": "a", "start_line": 1, "EndLine": 2},
            {"path": "a", "line_start": 1, "line_end": 2},
        ),
        ("read_file", {"path": "a", "ByteOffset": 5}, {"path": "a", "offset": 5}),
        ("git_show", {"rev": "x"}, {"ref": "x"}),
        ("git_show", {"revision": "x"}, {"ref": "x"}),
        ("git_show", {"object": "x"}, {"ref": "x"}),
        ("git_show", {"commit": "x"}, {"ref": "x"}),
        ("git_show", {"commit_or_ref": "x"}, {"ref": "x"}),
        ("git_show", {"commit_hash": "x"}, {"ref": "x"}),
        ("git_log", {"max_count": 3}, {"count": 3}),
        ("git_log", {"n": 3}, {"count": 3}),
        ("git_log", {"limit": 3}, {"count": 3}),
        ("exec", {"cmd": "ls"}, {"command": "ls"}),
        ("exec", {"command": "make", "workdir": "sub"}, {"command": "make", "cwd": "sub"}),
        ("raw_exec", {"command": "make", "Cwd": "sub"}, {"command": "make", "cwd": "sub"}),
        (
            "unsafe_exec",
            {"command": "make", "working_directory": "sub"},
            {"command": "make", "cwd": "sub"},
        ),
        ("exec", {"CommandLine": "ls"}, {"command": "ls"}),
        ("exec_wait", {"job_id": "j", "timeout_ms": 5}, {"job_id": "j", "wait_ms": 5}),
        ("grep_files", {"query": "x"}, {"pattern": "x"}),
        ("grep_files", {"pattern": "x", "max_results": 3}, {"pattern": "x", "limit": 3}),
        ("copy_file", {"source": "a", "destination": "b"}, {"src": "a", "dest": "b"}),
        ("copy_file", {"src": "a", "dst": "b"}, {"src": "a", "dest": "b"}),
        ("web_search", {"query": "x"}, {"query": "x"}),
        (
            "edit_file",
            {
                "path": "a",
                "edits": [
                    {"old_text": "1", "new_text": "2"},
                    {"oldString": "3", "new_string": "4"},
                ],
            },
            {
                "path": "a",
                "edits": [{"oldText": "1", "newText": "2"}, {"oldText": "3", "newText": "4"}],
            },
        ),
    ],
)
def test_another_spelling_reaches_the_tool_under_its_own_name(
    tmp_path: Path, tool: str, given: dict[str, object], meant: dict[str, object]
) -> None:
    assert _received(tmp_path, tool, given) == meant


@pytest.mark.parametrize(
    ("tool", "params", "named"),
    [
        ("read_file", {"path": "a", "line_count": 5}, "line_count"),
        ("exec", {"command": "make", "cwd": "a", "workdir": "b"}, "workdir"),
        ("git_diff", {"path": "a"}, "path"),
        ("git_log", {"ref": "main"}, "ref"),
        ("git_show", {"ref": "a", "rev": "b"}, "rev"),
        ("git_show", {"rev": "a", "commit": "b"}, "commit"),
        ("edit_file", {"path": "a", "edits": [{"oldText": "1", "replaceAll": True}]}, "replaceAll"),
        ("edit_file", {"path": "a", "old_string": "1", "new_string": "2"}, "old_string"),
        ("list_allowed_roots", {"path": "a"}, "path"),
    ],
)
def test_an_argument_that_means_nothing_here_is_reported(
    tmp_path: Path, tool: str, params: dict[str, object], named: str
) -> None:
    with pytest.raises(InvalidParamsError) as caught:
        _received(tmp_path, tool, params)
    assert tool in str(caught.value)
    assert named in str(caught.value)
    assert "Accepted arguments" in str(caught.value)


def test_the_reported_shape_of_edits_is_complete(tmp_path: Path) -> None:
    with pytest.raises(InvalidParamsError, match=r"edits \(list of \{oldText, newText\}\)"):
        _received(tmp_path, "edit_file", {"path": "a", "old_string": "1", "new_string": "2"})


def test_the_arguments_of_a_proxied_tool_pass_unchanged(tmp_path: Path) -> None:
    params: dict[str, object] = {"rev": "x", "other": 1}
    assert _received(tmp_path, "git_show", params, capability="UpstreamToolUse") == params


def test_an_edit_with_the_other_spelling_is_applied(tmp_path: Path) -> None:
    target = tmp_path / "a.txt"
    target.write_text("one\n")
    result = _bridge(tmp_path).dispatch(
        "edit_file", {"path": "a.txt", "edits": [{"old_text": "one", "new_text": "two"}]}
    )
    assert '"applied"' in _text(result)
    assert target.read_text() == "two\n"
