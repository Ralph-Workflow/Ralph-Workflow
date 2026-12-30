from __future__ import annotations

import base64
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.multimodal.capabilities import MultimodalModelIdentity
from ralph.mcp.multimodal.resources import MediaManifest
from ralph.mcp.server.runtime import JsonRpcRequest, McpServer, ServerState
from tests._support.typed_accessors import must_dict_list, must_mapping, must_str
from tests.integration._multimodal_e2e_fixtures import (
    TINY_PDF_BYTES,
    TINY_PNG_BYTES,
    build_multimodal_harness,
    install_media_backend,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

pytestmark = pytest.mark.timeout_seconds(10)

_CODEX_IDENTITY = MultimodalModelIdentity(provider="unknown", model_id=None, transport="codex")


RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_restricted_transport_cannot_read_withheld_image_bytes": (
        "Codex 0.180.0 was given images through an MCP server and described their "
        "pixels, so resources/read serves them to it like to every other client"
    ),
}


def _connect(server: McpServer, name: str, version: str) -> None:
    client = {"clientInfo": {"name": name, "version": version}}
    _result, error, _ = _rpc(server, ServerState.RUNNING, "initialize", client, 0)
    assert error is None, error


def _rpc(
    server: McpServer, state: ServerState, method: str, params: dict[str, object], msg_id: int
) -> tuple[Mapping[str, object] | None, Mapping[str, object] | None, ServerState]:
    response, next_state = server.handle_request(
        JsonRpcRequest(jsonrpc="2.0", method=method, params=params, msg_id=msg_id),
        state,
    )
    return response.result, response.error, next_state


def _read_media_uri(server: McpServer, state: ServerState, path: str, msg_id: int) -> str:
    result, error, _ = _rpc(
        server, state, "tools/call", {"name": "read_media", "arguments": {"path": path}}, msg_id
    )
    assert error is None, error
    assert result is not None
    for block in must_dict_list(result["content"]):
        mapping = must_mapping(block)
        if mapping.get("type") == "resource_link":
            return must_str(mapping["uri"])
    raise AssertionError(f"no resource link in {result['content']}")


def test_codex_can_read_a_pdf_resource(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server, _workspace, backend, session = build_multimodal_harness()
    install_media_backend(monkeypatch, backend)
    session.model_identity = _CODEX_IDENTITY
    session.stored_capability_profile = None
    state = ServerState.RUNNING

    uri = _read_media_uri(server, state, "report.pdf", 1)
    result, error, _ = _rpc(server, state, "resources/read", {"uri": uri}, 2)

    assert error is None, error
    assert result is not None
    block = must_mapping(must_dict_list(result["contents"])[0])
    assert base64.b64decode(must_str(block["blob"])) == TINY_PDF_BYTES


def test_codex_can_read_an_image_resource(monkeypatch: pytest.MonkeyPatch) -> None:
    server, _workspace, backend, session = build_multimodal_harness()
    install_media_backend(monkeypatch, backend)
    session.model_identity = _CODEX_IDENTITY
    session.stored_capability_profile = None
    _connect(server, "codex-mcp-client", "0.180.0")
    entry = session.media_manifest.add(
        title="screenshot.png",
        mime_type="image/png",
        modality="image",
        raw_bytes=TINY_PNG_BYTES,
    )

    result, error, _ = _rpc(server, ServerState.RUNNING, "resources/read", {"uri": entry.uri}, 1)

    assert error is None, error
    assert result is not None
    block = must_mapping(must_dict_list(result["contents"])[0])
    assert base64.b64decode(must_str(block["blob"])) == TINY_PNG_BYTES


def test_the_version_codex_states_when_connecting_decides_about_images(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server, _workspace, backend, session = build_multimodal_harness()
    install_media_backend(monkeypatch, backend)
    session.model_identity = _CODEX_IDENTITY
    session.stored_capability_profile = None
    call: dict[str, object] = {"name": "read_media", "arguments": {"path": "screenshot.png"}}

    seen: list[object] = []
    for name, version in (
        ("codex-mcp-client", "0.180.0"),
        ("ralph-preflight", "0"),
        ("codex-mcp-client", "0.147.0"),
    ):
        _connect(server, name, version)
        result, error, _ = _rpc(server, ServerState.RUNNING, "tools/call", call, 1)
        assert error is None, error
        assert result is not None
        seen.append([must_mapping(b)["type"] for b in must_dict_list(result["content"])])

    assert seen == [["image"], ["image"], ["text"]]


def test_an_old_codex_cannot_read_an_image_resource(monkeypatch: pytest.MonkeyPatch) -> None:
    server, _workspace, backend, session = build_multimodal_harness()
    install_media_backend(monkeypatch, backend)
    session.model_identity = _CODEX_IDENTITY
    session.stored_capability_profile = None
    _connect(server, "codex-mcp-client", "0.147.0")
    entry = session.media_manifest.add(
        title="screenshot.png",
        mime_type="image/png",
        modality="image",
        raw_bytes=TINY_PNG_BYTES,
    )

    result, error, _ = _rpc(server, ServerState.RUNNING, "resources/read", {"uri": entry.uri}, 1)

    assert result is None
    assert error is not None
    message = must_str(error["message"])
    assert "0.147.0" in message
    assert "Do not retry" in message


def test_an_unknown_resource_names_the_correct_next_call() -> None:
    server, _workspace, _backend, _session = build_multimodal_harness()
    uri = "ralph://media/" + "e6a8b699" * 8

    _result, error, _ = _rpc(server, ServerState.RUNNING, "resources/read", {"uri": uri}, 1)

    assert error is not None
    message = must_str(error["message"])
    assert "sha256" in message
    assert "Call read_media with path set to the file's own path" in message


def test_a_handle_from_an_earlier_session_opens(monkeypatch: pytest.MonkeyPatch) -> None:
    server, workspace, backend, session = build_multimodal_harness()
    install_media_backend(monkeypatch, backend)
    read: dict[str, object] = {"uri": _read_media_uri(server, ServerState.RUNNING, "report.pdf", 1)}
    session.media_manifest = MediaManifest()
    backend.unlink(Path(workspace.absolute_path("report.pdf")))

    result, error, _ = _rpc(server, ServerState.RUNNING, "resources/read", read, 2)

    assert error is None, error
    assert result is not None
    block = must_mapping(must_dict_list(result["contents"])[0])
    assert base64.b64decode(must_str(block["blob"])) == TINY_PDF_BYTES
    assert block["mimeType"] == "application/pdf"

    session.capabilities.discard("media.read")
    denied, error, _ = _rpc(server, ServerState.RUNNING, "resources/read", read, 3)
    assert denied is None
    assert error is not None


@pytest.mark.parametrize("earlier_session", [False, True])
@pytest.mark.parametrize("method", ["resources/read", "tools/call"])
def test_a_handle_whose_file_is_gone_names_the_next_step(
    monkeypatch: pytest.MonkeyPatch, method: str, earlier_session: bool
) -> None:
    server, workspace, backend, session = build_multimodal_harness()
    install_media_backend(monkeypatch, backend)
    uri = _read_media_uri(server, ServerState.RUNNING, "report.pdf", 1)
    entry = session.media_manifest.list_entries()[0]
    for path in (entry.cache_path, entry.source_path):
        backend.unlink(Path(workspace.absolute_path(path)))
    if earlier_session:
        session.media_manifest = MediaManifest()
    params: dict[str, object] = (
        {"uri": uri}
        if method == "resources/read"
        else {"name": "read_media", "arguments": {"path": uri}}
    )

    result, error, _ = _rpc(server, ServerState.RUNNING, method, params, 2)

    text = str(error or result)
    assert "Call read_media with path='report.pdf'" in text
    assert "recreate" in text
