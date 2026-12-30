from __future__ import annotations

import io
import json
from email.message import Message
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.multimodal.capabilities import MultimodalModelIdentity
from ralph.mcp.server._fallback_http_handler import _FallbackHttpHandler
from ralph.mcp.server._fallback_http_server import _FallbackHttpServer
from ralph.mcp.server._json_rpc_response import JsonRpcResponse
from ralph.mcp.server._runtime_constants import DEFAULT_MOUNT_PATH
from ralph.mcp.server._server_state import ServerState
from tests._support.typed_accessors import must_dict_list, must_mapping
from tests.integration._multimodal_e2e_fixtures import (
    build_multimodal_harness,
    install_media_backend,
)

if TYPE_CHECKING:
    from ralph.mcp.server.runtime import McpServer


class _ExplodingSessionIdSession:
    def __init__(self) -> None:
        self.tool_output_sink_entry: object = None

    @property
    def session_id(self) -> str:
        raise ValueError("session file corrupt")


class _StreamingProbeSession:
    def __init__(self) -> None:
        self.tool_output_sink_entry: object = None

    session_id = "sess-1"


class _Mcp:
    def __init__(self, session: object) -> None:
        self._session = session
        self.sink_active_during_dispatch: list[bool] = []

    def handle_request(self, request: object, state: object) -> tuple[JsonRpcResponse, object]:
        self.sink_active_during_dispatch.append(
            getattr(self._session, "tool_output_sink_entry", None) is not None
        )
        msg_id = getattr(request, "msg_id", None)
        return (
            JsonRpcResponse(jsonrpc="2.0", result={"content": []}, msg_id=msg_id),
            state,
        )


class _Server(_FallbackHttpServer):
    def __init__(self, mcp: _Mcp | McpServer) -> None:
        self.mcp_server = mcp
        self.state: object = ServerState.RUNNING

    def server_bind(self) -> None:
        pass

    def server_activate(self) -> None:
        pass


def _post(
    server: _Server,
    body: dict[str, object],
    *,
    declared_length: int | None = None,
    user_agent: str | None = None,
) -> str:
    payload = json.dumps(body).encode("utf-8")
    headers = Message()
    headers["Content-Length"] = str(
        declared_length if declared_length is not None else len(payload)
    )
    if user_agent is not None:
        headers["User-Agent"] = user_agent
    wfile = io.BytesIO()

    handler = object.__new__(_FallbackHttpHandler)
    handler.path = DEFAULT_MOUNT_PATH
    handler.headers = headers
    handler.rfile = io.BytesIO(payload)
    handler.wfile = wfile
    handler.send_response = lambda code: None
    handler.send_header = lambda name, value: None
    handler.end_headers = lambda: None
    handler.server = server

    handler.do_POST()
    return wfile.getvalue().decode("utf-8")


def test_initialize_with_corrupt_session_file_still_writes_response() -> None:
    server = _Server(_Mcp(_ExplodingSessionIdSession()))

    raw = _post(
        server,
        {"jsonrpc": "2.0", "method": "initialize", "id": "init-1", "params": {}},
    )

    assert raw, "initialize response was destroyed by a session-id read failure"
    assert "init-1" in raw


def test_short_request_body_reports_truncation() -> None:
    raw = _post(
        _Server(_Mcp(_StreamingProbeSession())),
        {"jsonrpc": "2.0", "method": "initialize", "id": "short", "params": {}},
        declared_length=10_000,
    )

    assert "truncated request body" in raw
    assert "JSONDecodeError" not in raw


def test_exec_alias_tools_call_streams_output() -> None:
    for alias in ("mcp__ralph__exec", "ralph_exec"):
        mcp = _Mcp(_StreamingProbeSession())
        raw = _post(
            _Server(mcp),
            {
                "jsonrpc": "2.0",
                "method": "tools/call",
                "id": "exec-1",
                "params": {"name": alias, "arguments": {"command": "echo hi"}},
            },
        )
        assert mcp.sink_active_during_dispatch == [True], (
            f"alias {alias!r} bypassed the exec streaming path"
        )
        assert "exec-1" in raw


def test_transport_regression_client_disconnect_does_not_emit_crash_traceback(
    capsys,
) -> None:
    server = _Server(_Mcp(_StreamingProbeSession()))

    def _raise_disconnect() -> None:
        raise ConnectionResetError(54, "Connection reset by peer")

    try:
        _raise_disconnect()
    except ConnectionResetError:
        server.handle_error((object(), ("127.0.0.1", 12345)), ("127.0.0.1", 12345))

    assert capsys.readouterr().err == ""


def test_unexpected_transport_error_still_emits_traceback(capsys) -> None:
    server = _Server(_Mcp(_StreamingProbeSession()))

    def _raise_runtime() -> None:
        raise RuntimeError("unexpected handler failure")

    try:
        _raise_runtime()
    except RuntimeError:
        server.handle_error((object(), ("127.0.0.1", 12345)), ("127.0.0.1", 12345))

    assert "unexpected handler failure" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("user_agent", "handshake", "expected"),
    [
        ("codex-mcp-client/0.180.0", None, "image"),
        ("codex-mcp-client/0.147.0", None, "text"),
        ("curl/8.0", None, "text"),
        (None, None, "text"),
        ("codex-mcp-client/0.180.0", "", "image"),
        ("codex-mcp-client/0.180.0", "0.147.0", "text"),
    ],
)
def test_a_replacement_server_learns_the_codex_version_from_the_tool_call(
    monkeypatch: pytest.MonkeyPatch, user_agent: str | None, handshake: str | None, expected: str
) -> None:
    mcp_server, _workspace, backend, session = build_multimodal_harness()
    server = _Server(mcp_server)
    install_media_backend(monkeypatch, backend)
    session.model_identity = MultimodalModelIdentity("unknown", transport="codex")
    session.stored_capability_profile = None
    if handshake is not None:
        client = {"clientInfo": {"name": "codex-mcp-client", "version": handshake}}
        _post(server, {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": client})

    raw = _post(
        server,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "read_media", "arguments": {"path": "screenshot.png"}},
        },
        user_agent=user_agent,
    )

    reply = must_mapping(json.loads(raw.partition("data: ")[2]))
    blocks = must_dict_list(must_mapping(reply["result"])["content"])
    assert [block["type"] for block in blocks] == [expected]
