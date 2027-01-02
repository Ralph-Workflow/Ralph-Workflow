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

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_function_calling_clients_see_the_places_of_a_search_as_a_plain_string": (
        "Replaced by test_function_calling_clients_see_one_or_a_list_as_a_plain_string, which "
        "checks the same for path of grep_files and for seven more arguments."
    ),
}

_LIST_ARGUMENTS = ("command", "argv", "args")
_ONE_OR_A_LIST = (
    ("grep_files", "path"),
    ("grep_files", "include"),
    ("grep_files", "exclude"),
    ("search_files", "exclude"),
    ("directory_tree", "exclude_patterns"),
    ("git_diff", "path"),
    ("git_log", "path"),
    ("git_show", "path"),
)


def _properties(root: Path, client_name: str, tool_name: str) -> dict[str, dict[str, object]]:
    session = AgentSession(
        session_id="session-1",
        run_id="run-1",
        drain="development",
        capabilities={"WorkspaceRead", "ProcessExecBounded", "GitStatusRead", "GitDiffRead"},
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
        if tool["name"] == tool_name
    )
    return {
        name: dict(must_mapping(value))
        for name, value in must_mapping(schema["properties"]).items()
    }


@pytest.mark.parametrize("client_name", ["opencode", "kimi-code"])
def test_function_calling_clients_see_exec_arguments_as_plain_strings(
    tmp_path: Path, client_name: str
) -> None:
    properties = _properties(tmp_path, client_name, "exec")

    for name in _LIST_ARGUMENTS:
        assert properties[name]["type"] == "string"
        assert "items" not in properties[name]
        assert properties[name]["description"]


def test_other_clients_still_see_string_or_array(tmp_path: Path) -> None:
    properties = _properties(tmp_path, "claude-code", "exec")

    for name in _LIST_ARGUMENTS:
        assert "oneOf" in properties[name]


@pytest.mark.parametrize("client_name", ["opencode", "kimi-code"])
@pytest.mark.parametrize(("tool", "name"), _ONE_OR_A_LIST)
def test_function_calling_clients_see_one_or_a_list_as_a_plain_string(
    tmp_path: Path, client_name: str, tool: str, name: str
) -> None:
    given = _properties(tmp_path, client_name, tool)[name]

    assert given["type"] == "string"
    assert "items" not in given
    assert '["' in str(given["description"])


@pytest.mark.parametrize(("tool", "name"), _ONE_OR_A_LIST)
def test_other_clients_see_one_or_a_list_as_both(tmp_path: Path, tool: str, name: str) -> None:
    assert _properties(tmp_path, "claude-code", tool)[name]["oneOf"] == [
        {"type": "string"},
        {"type": "array", "items": {"type": "string"}},
    ]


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


@pytest.mark.parametrize(
    ("arguments", "corrected"),
    [
        ({"command": "head", "args": ["-n", 5]}, '"args": ["-n", "5"]'),
        ({"command": "head", "args": '["-n", 5]'}, '"args": ["-n", "5"]'),
        ({"command": "true | head", "args": ["-n", 5]}, '"args": ["-n", "5"]'),
        ({"command": ["head", "-n", 5]}, '"command": ["head", "-n", "5"]'),
        ({"command": '["head","-n",5]'}, '"command": ["head", "-n", "5"]'),
        ({"argv": ["head", "-n", 5]}, '"argv": ["head", "-n", "5"]'),
        ({"argv": '["head", "-n", 5]'}, '"argv": ["head", "-n", "5"]'),
        ({"command": "x", "args": [True, None, 1.5]}, '"args": ["true", "null", "1.5"]'),
        ({"command": "x", "args": [{"a": True}, [None]]}, r'"args": ["{\"a\": true}", "[null]"]'),
        ({"command": "x", "args": "[{1, 2}]"}, '"args": ["{1, 2}"]'),
        ({"command": "head", "args": 5}, '"args": ["5"]'),
        ({"command": "true | head", "args": False}, '"args": ["false"]'),
        ({"command": "head", "args": {"a": 1}}, r'"args": ["{\"a\": 1}"]'),
    ],
)
def test_a_refused_list_shows_the_corrected_call(
    arguments: dict[str, object], corrected: str
) -> None:
    with pytest.raises(InvalidParamsError) as refused:
        parse_exec_params(arguments)

    assert corrected in str(refused.value)


@pytest.mark.parametrize("text", ["[1,2]", "[5]"])
def test_refused_args_text_shows_how_to_pass_it_as_one_argument(text: str) -> None:
    with pytest.raises(InvalidParamsError) as refused:
        parse_exec_params({"command": "grep", "args": text})

    assert f'"args": ["{text}"]' in str(refused.value)
    assert parse_exec_params({"command": "grep", "args": [text]}).args == [text]


def test_a_shell_test_of_one_number_stays_a_shell_test() -> None:
    assert parse_exec_params({"command": "[ 5 ]"}).args == ["5", "]"]


def test_null_args_mean_no_arguments() -> None:
    assert parse_exec_params({"command": "ls", "args": None}).args == []
