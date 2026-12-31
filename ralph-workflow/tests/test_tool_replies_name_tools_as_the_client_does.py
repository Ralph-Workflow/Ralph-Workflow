from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Final

import pytest

import ralph.mcp.explore.handlers as explore_handlers
from ralph.config.enums import AgentTransport
from ralph.mcp.artifacts.md_draft_io import mark_md_draft_seeded, save_md_draft
from ralph.mcp.explore import recovery
from ralph.mcp.multimodal.capabilities import UNKNOWN_IDENTITY
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.server import JsonRpcRequest, McpServer
from ralph.mcp.server.runtime import ServerState
from ralph.mcp.tools.bridge import (
    ToolBridge,
    ToolDefinition,
    ToolDispatchError,
    ToolMetadata,
    build_ralph_tool_registry,
)
from ralph.mcp.tools.client_tool_names import TOOL_NAME_PREFIX_ENV, tool_name_prefix_for_transport
from ralph.mcp.tools.names import RalphToolName
from ralph.prompts.types import SessionCapabilities, SessionDrain
from ralph.workspace.fs import FsWorkspace
from tests._support.typed_accessors import must_mapping

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_tool_that_does_not_exist": (
        "the refused name is shown with the client's prefix, so it differs from the suggested one"
    ),
}

_CLIENTS: Final = (
    AgentTransport.OPENCODE,
    AgentTransport.CODEX,
    AgentTransport.CLAUDE,
    AgentTransport.AGY,
)
_SESSION_DEFAULTS: Final = SessionCapabilities.defaults_for_drain(SessionDrain.DEVELOPMENT)
_TOOL_NAMES: Final[str] = "|".join(
    sorted((tool.value for tool in RalphToolName if "_" in tool.value), key=len, reverse=True)
)
_MENTION: Final = re.compile(rf"(?<![\w./-])((?:mcp__ralph__|ralph_)?)({_TOOL_NAMES})(?![\w/-])")
_VALID_VERDICT: Final[str] = "---\ntype: development_result\nstatus: completed\n---\n\nDone.\n"


class _Client:
    def __init__(self, root: Path, transport: AgentTransport) -> None:
        self.prefix = tool_name_prefix_for_transport(transport)
        self.root = root
        self.session = AgentSession(
            session_id="s",
            run_id="r",
            drain="development",
            capabilities={item.value for item in _SESSION_DEFAULTS.capabilities.to_vec()},
            model_identity=UNKNOWN_IDENTITY,
        )
        workspace = FsWorkspace(root)
        self.server = McpServer(
            session=self.session,
            workspace=workspace,
            registry=build_ralph_tool_registry(self.session, workspace),
        )

    def request(self, method: str, params: dict[str, object]) -> str:
        response, _ = self.server.handle_request(
            JsonRpcRequest(jsonrpc="2.0", method=method, params=params, msg_id=1),
            ServerState.RUNNING,
        )
        return json.dumps(response.error or response.result)

    def call(self, tool: str, **arguments: object) -> str:
        response, _ = self.server.handle_request(
            JsonRpcRequest(
                jsonrpc="2.0",
                method="tools/call",
                params={"name": tool, "arguments": arguments},
                msg_id=1,
            ),
            ServerState.RUNNING,
        )
        if response.error is not None:
            return str(response.error["message"])
        content = must_mapping(response.result)["content"]
        assert isinstance(content, list)
        return str(must_mapping(content[0])["text"])


@pytest.fixture(params=_CLIENTS, ids=str)
def client(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[_Client]:
    transport: AgentTransport = request.param
    connected = _Client(tmp_path, transport)
    monkeypatch.setenv(TOOL_NAME_PREFIX_ENV, connected.prefix)
    yield connected
    recovery.clear_pending_recovery()


def _assert_names(text: str, prefix: str, *expected: str) -> None:
    mentions = _MENTION.findall(text)
    assert {name for _prefix, name in mentions} >= set(expected), text
    assert {found for found, _name in mentions} == {prefix}, text


@pytest.mark.parametrize(
    "tool", ["ralph_submit_md_artifact", "ralph_stage_md_artifact", "ralph_get_md_draft"]
)
def test_draft_replies(client: _Client, tool: str) -> None:
    given = {} if tool == "ralph_get_md_draft" else {"content": "no frontmatter"}

    reply: dict[str, object] = json.loads(
        client.call(tool, artifact_type="development_result", **given)
    )

    _assert_names(
        str(reply["repair_hint"]),
        client.prefix,
        "ralph_edit_md_artifact",
        "ralph_finalize_md_artifact",
        "ralph_get_md_draft",
    )


def test_adding_to_a_restored_draft(client: _Client) -> None:
    folder = client.root / ".agent" / "artifacts"
    save_md_draft(folder, "development_result", _VALID_VERDICT)
    mark_md_draft_seeded(folder, "development_result")

    reply = client.call(
        "ralph_stage_md_artifact",
        artifact_type="development_result",
        content="more",
        mode="append",
    )

    assert "draft was restored" in reply
    _assert_names(reply, client.prefix, "ralph_edit_md_artifact")


def _index(client: _Client) -> explore_handlers.ExploreIndex:
    handle = explore_handlers.open_explore_index(client.root)
    assert handle is not None
    client.session.explore_index = handle
    return handle


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("ralph_graph", {"query_type": "neighbors", "target": "read_file"}),
        ("read_file", {"symbol": "read_file"}),
    ],
)
def test_search_advice_keeps_the_name_that_was_asked_for(
    client: _Client, tool: str, arguments: dict[str, object]
) -> None:
    handle = _index(client)

    advice = str(json.loads(client.call(tool, **arguments))["advice"])

    handle.store.close()
    assert f"{client.prefix}grep_files" in advice.split()
    assert re.search(r'["+]read_file(?:"|\\\\b)', advice), advice


def test_unknown_symbol_counts(client: _Client) -> None:
    (client.root / "a.ts").write_text("let a = 1\n", encoding="utf-8")
    handle = _index(client)

    reply = client.call("list_directory", path=".", view="compact")

    handle.store.close()
    note = next(line for line in reply.split('"') if "null means not known" in line)
    _assert_names(note, client.prefix, "read_file", "grep_files")


def test_an_edit_whose_target_is_not_found(client: _Client) -> None:
    (client.root / "a.py").write_text("a = 1\n", encoding="utf-8")
    handle = _index(client)

    reply = client.call(
        "edit_file",
        path="a.py",
        edits=[{"oldText": "1", "newText": "2"}],
        target={"symbol": "a"},
    )

    handle.store.close()
    _assert_names(str(json.loads(reply)["advice"]), client.prefix, "edit_file")


@pytest.mark.parametrize(
    ("tool", "arguments", "named"),
    [
        ("ralph_graph", {"query_type": "hubs"}, ("grep_files", "read_file")),
        ("ralph_reindex", {}, ("grep_files", "search_files")),
    ],
)
def test_an_index_that_cannot_be_opened(
    client: _Client,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    arguments: dict[str, object],
    named: tuple[str, ...],
) -> None:
    monkeypatch.setattr(explore_handlers, "open_explore_index", lambda _root: None)

    reply = client.call(tool, **arguments)

    _assert_names(str(json.loads(reply)["next"]), client.prefix, *named)


def test_a_media_file_that_is_gone(client: _Client) -> None:
    source = client.root / "paper.pdf"
    source.write_bytes(b"%PDF-1.4\n")
    client.request("tools/call", {"name": "read_media", "arguments": {"path": "paper.pdf"}})
    entry = client.session.media_manifest.list_entries()[0]
    for copy in [path for path in client.root.rglob("*") if path.is_file()]:
        if copy.read_bytes().startswith(b"%PDF"):
            copy.unlink()

    reply = client.call("read_media", path=entry.uri)

    assert "is gone" in reply
    _assert_names(reply, client.prefix, "read_media")


def test_the_media_resource_template(client: _Client) -> None:
    _assert_names(client.request("resources/templates/list", {}), client.prefix, "read_media")


@pytest.mark.parametrize(
    ("called", "advised"),
    [
        ("ralph_submit_artifact", "Call '{}ralph_submit_md_artifact' instead"),
        ("ralph__exec", "Did you mean '{}exec'?"),
        ("ralph_read_file", "Did you mean '{}read_file'?"),
        ("no_such_tool", "Available tools: {}append_file, {}coordinate"),
    ],
)
def test_a_tool_that_does_not_exist(client: _Client, called: str, advised: str) -> None:
    reply = client.call(called)

    assert f"Tool '{client.prefix}{called}' is not registered" in reply
    assert advised.replace("{}", client.prefix) in reply
    assert f"Did you mean '{client.prefix}{called}'" not in reply


@pytest.mark.parametrize(
    ("alias", "clients_that_show_it"),
    [
        (
            "ralph_custom__palate__refs_get",
            {AgentTransport.OPENCODE, AgentTransport.CODEX, AgentTransport.CLAUDE},
        ),
        ("ralph_custom__docs-mcp__get-item", set()),
        ("ralph_custom__docs.srv__get_item", set()),
    ],
)
@pytest.mark.parametrize("transport", _CLIENTS, ids=str)
def test_a_passed_on_tool_is_named_only_if_the_client_keeps_its_name(
    monkeypatch: pytest.MonkeyPatch,
    transport: AgentTransport,
    alias: str,
    clients_that_show_it: set[AgentTransport],
) -> None:
    prefix = tool_name_prefix_for_transport(transport)
    monkeypatch.setenv(TOOL_NAME_PREFIX_ENV, prefix)
    bridge = ToolBridge()
    for name in ("exec", alias):
        bridge.register(
            ToolMetadata(
                definition=ToolDefinition(name=name, description="d", input_schema={}),
                required_capability="UpstreamToolUse",
            ),
            lambda _session, _workspace, _params: None,
        )

    with pytest.raises(ToolDispatchError) as unknown:
        bridge.get("no_such_tool")
    with pytest.raises(ToolDispatchError) as misnamed:
        bridge.get(f"ralph__{alias}")

    if transport in clients_that_show_it:
        assert str(unknown.value).endswith(f"Available tools: {prefix}exec, {prefix}{alias}")
        assert f"Did you mean '{prefix}{alias}'?" in str(misnamed.value)
    else:
        assert str(unknown.value).endswith(
            f"Available tools: {prefix}exec, and 1 more under the name in your tool list"
        )
        assert "Did you mean" not in str(misnamed.value)
