from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.server.runtime import (
    JsonRpcRequest,
    McpServer,
    ServerState,
    build_ralph_tool_registry,
)
from ralph.mcp.tools.coordination import InvalidParamsError
from ralph.mcp.tools.exec import parse_exec_params
from ralph.workspace.fs import FsWorkspace
from tests._support.typed_accessors import must_mapping

if TYPE_CHECKING:
    from pathlib import Path

_LIST_ARGUMENTS = ("command", "argv", "args")


def _exec_properties(root: Path, client_name: str) -> dict[str, dict[str, object]]:
    session = AgentSession(
        session_id="session-1",
        run_id="run-1",
        drain="development",
        capabilities={"WorkspaceRead", "ProcessExecBounded"},
        broker_secret="exec-secret",
    )
    workspace = FsWorkspace(root)
    server = McpServer(session, workspace, build_ralph_tool_registry(session, workspace))
    server.handle_request(
        JsonRpcRequest(
            jsonrpc="2.0",
            method="initialize",
            msg_id=1,
            params={"clientInfo": {"name": client_name, "version": "1"}},
        ),
        ServerState.RUNNING,
    )
    response, _ = server.handle_request(
        JsonRpcRequest(jsonrpc="2.0", method="tools/list", msg_id=2), ServerState.RUNNING
    )
    assert response is not None
    assert response.result is not None
    schema = next(
        must_mapping(tool["inputSchema"])
        for tool in response.result["tools"]
        if tool["name"] == "exec"
    )
    return {
        name: dict(must_mapping(value))
        for name, value in must_mapping(schema["properties"]).items()
    }


@pytest.mark.parametrize("client_name", ["opencode", "kimi-code"])
def test_function_calling_clients_see_exec_arguments_as_plain_strings(
    tmp_path: Path, client_name: str
) -> None:
    properties = _exec_properties(tmp_path, client_name)

    for name in _LIST_ARGUMENTS:
        assert properties[name]["type"] == "string"
        assert "items" not in properties[name]
        assert properties[name]["description"]


def test_other_clients_still_see_string_or_array(tmp_path: Path) -> None:
    properties = _exec_properties(tmp_path, "claude-code")

    for name in _LIST_ARGUMENTS:
        assert "oneOf" in properties[name]


@pytest.mark.parametrize(
    "arguments",
    [
        {"command": ["grep", "-r", "a b", "."]},
        {"command": '["grep", "-r", "a b", "."]'},
        {"argv": ["grep", "-r", "a b", "."]},
        {"argv": '["grep", "-r", "a b", "."]'},
        {"command": "grep", "args": ["-r", "a b", "."]},
        {"command": "grep", "args": '["-r", "a b", "."]'},
        {"command": "grep -r 'a b' ."},
    ],
)
def test_every_form_of_the_arguments_runs_the_same_command(arguments: dict[str, object]) -> None:
    parsed = parse_exec_params(arguments)

    assert [parsed.command, *parsed.args] == ["grep", "-r", "a b", "."]
    assert parsed.shell_command is None


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ("[]", []),
        ("[ ]", []),
        ('[ "-r", "a b" ]', ["-r", "a b"]),
        ('[\n  "-r",\n  "a b"\n]', ["-r", "a b"]),
        ("[ '-r', 'a b' ]", ["-r", "a b"]),
        ("[a-z]+ notes.txt", ["[a-z]+", "notes.txt"]),
        ("[0-9]", ["[0-9]"]),
    ],
)
def test_args_written_as_a_list_run_as_that_list(args: str, expected: list[str]) -> None:
    assert parse_exec_params({"command": "grep", "args": args}).args == expected


@pytest.mark.parametrize(
    "arguments",
    [
        {"command": "head", "args": '["-n", 5]'},
        {"command": "head", "args": '["-n", ["5"]]'},
        {"command": "head", "args": '["-n", "5"'},
        {"command": "head", "args": '[ "-n" "5" x]'},
    ],
)
def test_args_text_that_is_not_a_list_of_strings_is_refused(arguments: dict[str, object]) -> None:
    with pytest.raises(InvalidParamsError, match=r'\["-n", "5"\]'):
        parse_exec_params(arguments)


@pytest.mark.parametrize("key", ["command", "argv"])
@pytest.mark.parametrize(
    "text",
    ['[ "grep", "-r", "a b" ]', '[\n  "grep",\n  "-r",\n  "a b"\n]'],
)
def test_a_spaced_or_multi_line_list_runs_as_argv(key: str, text: str) -> None:
    parsed = parse_exec_params({key: text})

    assert [parsed.command, *parsed.args] == ["grep", "-r", "a b"]
    assert parsed.shell_command is None


@pytest.mark.parametrize("command", ["[ -f x ] && echo y", '[ "$x" ] && echo y'])
def test_a_shell_test_stays_a_shell_command(command: str) -> None:
    assert parse_exec_params({"command": command}).shell_command == command
