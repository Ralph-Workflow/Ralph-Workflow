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
from ralph.mcp.tools.tool_content import ToolContent
from ralph.mcp.tools.tool_result import ToolResult
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from pathlib import Path

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_an_argument_that_means_nothing_here_is_reported": "path and ref of the git tools, line_count, replaceAll and a single edit beside the path now reach the tool, so the refused examples are arguments that still have no meaning; two known names with different values are now refused with both names instead of the list of accepted arguments, so those four cases moved to tests/test_tool_argument_conflicts.py",
    "test_an_argument_that_changes_nothing_is_noted_in_the_result": "cached and paths now reach git_diff, so the ignored examples are arguments it still lacks, and max_runtime_ms now extends a job in exec_wait",
    "test_a_noted_argument_of_an_edit_does_not_reach_the_tool": "replaceAll is now an argument of an edit, so the ignored example is another one",
    "test_the_new_limit_of_a_waiting_job_reaches_the_tool": "exec_wait can now extend the limit of a running job, so max_runtime_ms reaches the tool instead of being noted as ignored; replaces test_the_limit_of_a_waiting_job_is_said_to_stay",
    "test_the_reported_shape_of_edits_is_complete": "a single edit beside the path is now accepted, so the example lacks its new text, and the shape now has replaceAll",
}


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

    def __call__(
        self, _session: object, _workspace: object, params: dict[str, object]
    ) -> ToolResult:
        self.params = params
        return ToolResult(content=[ToolContent.text_content("ok")], is_error=False)


def _dispatched(
    root: Path, tool: str, params: dict[str, object], *, capability: str = "WorkspaceRead"
) -> tuple[dict[str, object], list[str]]:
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
    result = bridge.dispatch(tool, params)
    assert isinstance(result, ToolResult)
    return recorder.params, [str(block.text) for block in result.content]


def received_by(
    root: Path, tool: str, params: dict[str, object], *, capability: str = "WorkspaceRead"
) -> dict[str, object]:
    return _dispatched(root, tool, params, capability=capability)[0]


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
    assert received_by(tmp_path, tool, given) == meant


@pytest.mark.parametrize(
    ("tool", "params", "named"),
    [
        ("read_file", {"path": "a", "offset": 1, "line_count": 5}, "line_count"),
        ("git_diff", {"stat": True}, "stat"),
        ("git_log", {"follow": True}, "follow"),
        ("edit_file", {"path": "a", "edits": [{"oldText": "1", "position": 1}]}, "position"),
        ("edit_file", {"path": "a", "old_string": "1"}, "old_string"),
        ("list_allowed_roots", {"path": "a"}, "path"),
        ("grep_files", {"pattern": "x", "rank_by": "changed"}, "rank_by"),
        ("grep_files", {"pattern": "x", "dedupe_by_symbol": True}, "dedupe_by_symbol"),
        ("grep_files", {"pattern": "x", "include_vendor": False}, "include_vendor"),
        ("exec", {"command": "a", "timeout": 5, "description": "b"}, "timeout"),
        ("report_progress", {"status": "a", "reason": "b"}, "reason"),
    ],
)
def test_an_argument_that_means_nothing_here_is_reported(
    tmp_path: Path, tool: str, params: dict[str, object], named: str
) -> None:
    with pytest.raises(InvalidParamsError) as caught:
        received_by(tmp_path, tool, params)
    assert tool in str(caught.value)
    assert named in str(caught.value)
    assert "Accepted arguments" in str(caught.value)


@pytest.mark.parametrize(
    ("tool", "params", "ignored"),
    [
        ("exec", {"command": "ls", "description": "list files"}, "description"),
        ("exec", {"command": "ls", "toolSummary": "a", "WaitMsBeforeAsync": 5}, "toolSummary"),
        ("exec", {"command": "ls", "max_output_tokens": 5}, "max_output_tokens"),
        ("exec_cancel", {"job_id": "j", "reason": "superseded"}, "reason"),
        ("git_status", {"ServerName": "ralph", "ToolName": "git_status"}, "ServerName, ToolName"),
        ("write_file", {"path": "a", "content": "b", "overwrite": True}, "overwrite"),
        ("git_diff", {"follow": None}, "follow"),
        ("grep_files", {"pattern": "x", "use_index": "never", "rank_by": "match"}, "use_index"),
        ("grep_files", {"pattern": "x", "dedupe_by_symbol": False}, "dedupe_by_symbol"),
    ],
)
def test_an_argument_that_changes_nothing_is_noted_in_the_result(
    tmp_path: Path, tool: str, params: dict[str, object], ignored: str
) -> None:
    received, said = _dispatched(tmp_path, tool, params)

    schema = _bridge(tmp_path).get(tool).metadata.definition.input_schema["properties"]
    assert isinstance(schema, dict)
    assert received == {name: value for name, value in params.items() if name in schema}
    assert said[0] == "ok"
    assert len(said) == 2
    assert f"ignored {ignored}" in said[1]


def test_a_noted_argument_of_an_edit_does_not_reach_the_tool(tmp_path: Path) -> None:
    edit = {"oldText": "1", "newText": "2"}
    received, said = _dispatched(
        tmp_path, "edit_file", {"path": "a", "edits": [{**edit, "description": "b"}]}
    )

    assert received["edits"] == [edit]
    assert "ignored edits[0].description" in said[1]


def test_the_new_limit_of_a_waiting_job_reaches_the_tool(tmp_path: Path) -> None:
    params = {"job_id": "j", "max_runtime_ms": 5}
    assert _dispatched(tmp_path, "exec_wait", params) == (params, ["ok"])


def test_the_same_value_under_two_names_is_no_conflict(tmp_path: Path) -> None:
    assert _dispatched(tmp_path, "exec", {"command": "ls", "cmd": "ls"}) == (
        {"command": "ls"},
        ["ok"],
    )


def test_the_reported_shape_of_edits_is_complete(tmp_path: Path) -> None:
    with pytest.raises(
        InvalidParamsError, match=r"edits \(list of \{oldText, newText, replaceAll\}\)"
    ):
        received_by(tmp_path, "edit_file", {"path": "a", "old_string": "1"})


def test_the_arguments_of_a_proxied_tool_pass_unchanged(tmp_path: Path) -> None:
    params: dict[str, object] = {"rev": "x", "other": 1}
    assert received_by(tmp_path, "git_show", params, capability="UpstreamToolUse") == params


def test_an_edit_with_the_other_spelling_is_applied(tmp_path: Path) -> None:
    target = tmp_path / "a.txt"
    target.write_text("one\n")
    result = _bridge(tmp_path).dispatch(
        "edit_file", {"path": "a.txt", "edits": [{"old_text": "one", "new_text": "two"}]}
    )
    assert '"applied"' in _text(result)
    assert target.read_text() == "two\n"
