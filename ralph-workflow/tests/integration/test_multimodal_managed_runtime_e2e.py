from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from ralph.config.mcp_models import McpConfig, MediaConfig
from ralph.mcp.multimodal.artifacts import SUPPORTED_MODALITIES
from ralph.mcp.multimodal.capabilities import (
    UNKNOWN_IDENTITY,
    DeliveryMode,
    MultimodalModelIdentity,
    get_delivery_mode,
)
from ralph.mcp.multimodal.resources import MediaManifest
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.server.runtime import (
    JsonRpcRequest,
    McpServer,
    ServerState,
    build_ralph_tool_registry,
)
from ralph.mcp.tools.names import RalphToolName
from ralph.mcp.upstream.config import UpstreamMcpServer
from ralph.mcp.upstream.models import UpstreamTool
from ralph.mcp.upstream.registry import UpstreamRegistry
from ralph.prompts.debug_dump import media_session_path
from ralph.prompts.materialize import collect_media_entries_for_phase
from ralph.workspace.fs import FsWorkspace
from ralph.workspace.memory import MemoryWorkspace
from tests._support.typed_accessors import must_mapping

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.subprocess_e2e


_TINY_PNG_BYTES = bytes(
    [
        0x89,
        0x50,
        0x4E,
        0x47,
        0x0D,
        0x0A,
        0x1A,
        0x0A,
        0x00,
        0x00,
        0x00,
        0x0D,
        0x49,
        0x48,
        0x44,
        0x52,
        0x00,
        0x00,
        0x00,
        0x01,
        0x00,
        0x00,
        0x00,
        0x01,
        0x08,
        0x02,
        0x00,
        0x00,
        0x00,
        0x90,
        0x77,
        0x53,
        0xDE,
        0x00,
        0x00,
        0x00,
        0x0C,
        0x49,
        0x44,
        0x41,
        0x54,
        0x08,
        0xD7,
        0x63,
        0xF8,
        0xCF,
        0xC0,
        0x00,
        0x00,
        0x00,
        0x02,
        0x00,
        0x01,
        0xE2,
        0x21,
        0xBC,
        0x33,
        0x00,
        0x00,
        0x00,
        0x00,
        0x49,
        0x45,
        0x4E,
        0x44,
        0xAE,
        0x42,
        0x60,
        0x82,
    ]
)

_TINY_PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"

_MULTIMODAL_CAPS = {
    "WorkspaceRead",
    "WorkspaceWriteAny",
    "WorkspaceMetadataRead",
    "WorkspaceEdit",
    "WorkspaceDelete",
    "GitStatusRead",
    "ProcessExecBounded",
    "ArtifactSubmit",
    "RunReportProgress",
    "EnvRead",
    "media.read",
}

_TEXT_ONLY_CAPS = _MULTIMODAL_CAPS - {"media.read"}


RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "managed runtime block counts": (
        "OpenCode drops resource_link blocks, so a text block after each link now says "
        "what the file is and how to open it; the block list is asserted in full"
    ),
    "test_claude_docx_round_trip_preserves_typed_document_or_replay_delivery": (
        "resource_reference and the bare media names are not MCP content types, so "
        "every client rejected the whole result; the MCP specification defines "
        "resource_link for a handle, with extra data under _meta"
    ),
}


def _build_server(
    workspace_path: Path,
    *,
    provider: str = "unknown",
    model_id: str | None = None,
    with_media: bool = True,
    media_enabled: bool | None = None,
) -> McpServer:
    caps = _MULTIMODAL_CAPS if with_media else _TEXT_ONLY_CAPS
    workspace = FsWorkspace(workspace_path)
    session = AgentSession(
        session_id="e2e-test",
        run_id="e2e-run",
        drain="development",
        capabilities=caps,
        model_identity=MultimodalModelIdentity(provider=provider, model_id=model_id),
    )
    mcp_config = (
        McpConfig(media=MediaConfig(enabled=media_enabled))
        if media_enabled is not None
        else McpConfig()
    )
    registry = build_ralph_tool_registry(session, workspace, mcp_config=mcp_config)
    return McpServer(session, workspace, registry)


def _initialize(server: McpServer, *, multimodal_client: bool = True) -> ServerState:
    capabilities: dict[str, object] = {}
    if multimodal_client:
        capabilities = {"media": {}, "image": {}}
    req = JsonRpcRequest(
        jsonrpc="2.0",
        method="initialize",
        params={
            "protocolVersion": "2024-11-05",
            "capabilities": capabilities,
            "clientInfo": {"name": "test", "version": "1.0"},
        },
        msg_id=1,
    )
    resp, state = server.handle_request(req, ServerState.UNINITIALIZED)
    assert resp is not None
    notif = JsonRpcRequest(jsonrpc="2.0", method="notifications/initialized", params={})
    _, state = server.handle_request(notif, state)
    return state


def _tools_list(server: McpServer, state: ServerState) -> set[str]:
    req = JsonRpcRequest(jsonrpc="2.0", method="tools/list", params={}, msg_id=2)
    resp, _ = server.handle_request(req, state)
    assert resp is not None and resp.result is not None
    tools = must_mapping(resp.result)["tools"]
    return {t["name"] for t in tools}


def _tool_call(
    server: McpServer,
    state: ServerState,
    name: str,
    args: dict[str, object],
    call_id: int = 10,
) -> dict[str, object]:
    req = JsonRpcRequest(
        jsonrpc="2.0",
        method="tools/call",
        params={"name": name, "arguments": args},
        msg_id=call_id,
    )
    resp, _ = server.handle_request(req, state)
    assert resp is not None
    return resp.result


@pytest.mark.integration
def test_default_handshake_exposes_multimodal_tools(tmp_path: Path) -> None:
    server = _build_server(tmp_path, with_media=True)
    state = _initialize(server, multimodal_client=False)
    tool_names = _tools_list(server, state)
    assert str(RalphToolName.READ_MEDIA) in tool_names
    assert str(RalphToolName.READ_IMAGE) in tool_names


@pytest.mark.integration
def test_explicit_media_disabled_keeps_multimodal_tools(tmp_path: Path) -> None:
    server = _build_server(tmp_path, with_media=True, media_enabled=False)
    state = _initialize(server, multimodal_client=False)
    tool_names = _tools_list(server, state)
    assert str(RalphToolName.READ_MEDIA) in tool_names
    assert str(RalphToolName.READ_IMAGE) in tool_names


@pytest.mark.integration
def test_multimodal_client_sees_default_on_media_tools(tmp_path: Path) -> None:
    server = _build_server(tmp_path, with_media=True)
    state = _initialize(server, multimodal_client=True)
    tool_names = _tools_list(server, state)
    assert str(RalphToolName.READ_MEDIA) in tool_names, (
        f"read_media must be visible for multimodal clients; visible tools: {tool_names}"
    )
    assert str(RalphToolName.READ_IMAGE) in tool_names, (
        f"read_image must be visible for multimodal clients; visible tools: {tool_names}"
    )


@pytest.mark.integration
def test_screenshot_png_round_trip_preserves_inline_or_replay_delivery(
    tmp_path: Path,
) -> None:
    png_file = tmp_path / "screenshot.png"
    png_file.write_bytes(_TINY_PNG_BYTES)

    server = _build_server(tmp_path, provider="claude", model_id="claude-3-5-sonnet-20241022")
    state = _initialize(server, multimodal_client=True)

    result = _tool_call(server, state, str(RalphToolName.READ_MEDIA), {"path": "screenshot.png"})

    assert result.get("isError") is not True, f"read_media returned error: {result}"
    content = result.get("content", [])
    assert len(content) == 1
    block = content[0]
    block_type = block.get("type")
    assert block_type == "image", f"Expected inline image, got type={block_type!r}"


@pytest.mark.integration
def test_pdf_resource_reference_is_retrievable_via_resources_read(
    tmp_path: Path,
) -> None:
    pdf_file = tmp_path / "report.pdf"
    pdf_file.write_bytes(_TINY_PDF_BYTES)

    server = _build_server(tmp_path, provider="unknown-provider")
    state = _initialize(server, multimodal_client=True)

    result = _tool_call(server, state, str(RalphToolName.READ_MEDIA), {"path": "report.pdf"})

    assert result.get("isError") is not True, f"read_media returned error: {result}"
    content = result.get("content", [])
    assert [block["type"] for block in content] == ["resource_link", "text"]
    block = content[0]
    assert block.get("type") == "resource_link", f"Expected resource_reference block, got: {block}"
    uri = str(block.get("uri", ""))
    assert uri.startswith("ralph://media/"), f"Expected ralph://media/ URI, got: {uri!r}"

    read_req = JsonRpcRequest(
        jsonrpc="2.0",
        method="resources/read",
        params={"uri": uri},
        msg_id=20,
    )
    read_resp, _ = server.handle_request(read_req, state)
    assert read_resp is not None and read_resp.result is not None
    contents = must_mapping(read_resp.result).get("contents", [])
    assert len(contents) == 1
    assert contents[0].get("uri") == uri
    assert isinstance(contents[0].get("blob"), str) and len(contents[0]["blob"]) > 0


def test_unknown_provider_preserves_supported_modalities_as_replayable_resources() -> None:
    for modality in sorted(SUPPORTED_MODALITIES):
        verdict = get_delivery_mode(UNKNOWN_IDENTITY, modality)
        if modality == "image":
            assert verdict.delivery == DeliveryMode.INLINE_IMAGE, (
                f"modality='image' must be INLINE_IMAGE even for unknown provider, "
                f"got {verdict.delivery!r}"
            )
            continue
        assert verdict.delivery == DeliveryMode.RESOURCE_REFERENCE_REPLAY, (
            f"modality={modality!r} must be RESOURCE_REFERENCE_REPLAY for unknown provider, "
            f"got {verdict.delivery!r}"
        )
        assert verdict.is_supported(), (
            f"modality={modality!r} must remain supported (not rejected) for unknown provider"
        )
        assert verdict.is_resource_reference(), (
            f"modality={modality!r} must be resource_reference for unknown provider"
        )


def test_upstream_mixed_modalities_are_normalized_without_silent_loss() -> None:

    class _FakeClient:
        def list_tools(self, timeout_s: float | None = None) -> list[object]:

            return [UpstreamTool(name="mix", description="mixed content tool")]

        def call_tool(self, _name: str, _args: object) -> dict[str, object]:
            return {
                "content": [
                    {"type": "text", "text": "header"},
                    {"type": "image", "data": "aGVsbG8=", "mimeType": "image/png"},
                    {"type": "audio", "data": "d29ybGQ=", "mimeType": "audio/mpeg"},
                ]
            }

    server = UpstreamMcpServer(name="mix_server", transport="http", url="http://unused")

    class _FakeSession:
        media_manifest = MediaManifest()

    registry = UpstreamRegistry.build(
        [server],
        client_factory=lambda _srv: _FakeClient(),
    )

    result = registry.call_tool("ralph_upstream__mix_server__mix", {}, session=_FakeSession())

    content = result.get("content", [])
    types = [block["type"] for block in content]
    assert types == ["text", "image", "resource_link", "text", "resource_link", "text"], content
    assert content[1]["data"] == "aGVsbG8="
    text_blocks = [b for b in content if b == {"type": "text", "text": "header"}]
    rr_blocks = [b for b in content if b.get("type") == "resource_link"]
    assert len(text_blocks) == 1, f"Expected 1 text block, got: {text_blocks}"
    assert len(rr_blocks) == 2, f"Expected 2 resource_reference blocks, got: {rr_blocks}"
    modalities = {b["_meta"]["modality"] for b in rr_blocks}
    assert modalities == {"image", "audio"}, (
        f"Expected image and audio modalities, got: {modalities}"
    )
    for rr in rr_blocks:
        assert rr["_meta"]["delivery"] == "resource_reference_replay", (
            f"Embedded upstream blocks must use resource_reference_replay delivery, "
            f"got: {rr.get('delivery')!r} for block: {rr}"
        )
        assert str(rr.get("uri", "")).startswith("ralph://media/"), (
            f"Embedded upstream blocks must have ralph://media/... URI, got: {rr.get('uri')!r}"
        )


def test_upstream_uri_backed_block_uses_resource_reference_delivery() -> None:

    class _FakeClient:
        def list_tools(self, timeout_s: float | None = None) -> list[object]:

            return [UpstreamTool(name="pdf_tool", description="returns a PDF URI")]

        def call_tool(self, _name: str, _args: object) -> dict[str, object]:
            return {
                "content": [
                    {
                        "type": "pdf",
                        "uri": "https://example.com/report.pdf",
                        "mimeType": "application/pdf",
                    },
                ]
            }

    server = UpstreamMcpServer(name="pdf_server", transport="http", url="http://unused")

    class _FakeSession:
        media_manifest = MediaManifest()

    registry = UpstreamRegistry.build(
        [server],
        client_factory=lambda _srv: _FakeClient(),
    )

    result = registry.call_tool("ralph_upstream__pdf_server__pdf_tool", {}, session=_FakeSession())

    content = result.get("content", [])
    assert [block["type"] for block in content] == ["resource_link", "text"]
    block = content[0]
    assert block.get("type") == "resource_link"
    assert block["_meta"]["delivery"] == "resource_reference", (
        f"URI-backed upstream blocks must use 'resource_reference' delivery, "
        f"got: {block.get('delivery')!r}"
    )
    assert block.get("uri") == "https://example.com/report.pdf", (
        f"URI-backed upstream blocks must preserve the external URI, got: {block.get('uri')!r}"
    )
    session = _FakeSession()
    registry.call_tool("ralph_upstream__pdf_server__pdf_tool", {}, session=session)
    assert session.media_manifest.is_empty(), (
        "URI-backed upstream blocks must NOT store entries in the session manifest"
    )


def test_prompt_sidecar_preserves_mixed_modality_metadata_for_runner_handoff() -> None:

    workspace = MemoryWorkspace()
    mixed_payload = json.dumps(
        {
            "schema_version": "2",
            "phase": "development",
            "artifacts": [
                {
                    "artifact_id": "img-001",
                    "uri": "ralph://media/img-001",
                    "mime_type": "image/png",
                    "title": "screenshot.png",
                    "modality": "image",
                    "delivery": "inline_image",
                    "reason": "Claude supports inline image delivery",
                    "source_path": "screenshots/cap.png",
                    "cache_path": "",
                    "source_uri": "",
                    "block_type": "",
                },
                {
                    "artifact_id": "pdf-002",
                    "uri": "ralph://media/pdf-002",
                    "mime_type": "application/pdf",
                    "title": "report.pdf",
                    "modality": "pdf",
                    "delivery": "typed_block",
                    "reason": "'pdf' delivered as typed block 'pdf' for provider 'claude'",
                    "source_path": "reports/report.pdf",
                    "cache_path": ".agent/tmp/media/report.pdf",
                    "source_uri": "",
                    "block_type": "pdf",
                },
                {
                    "artifact_id": "aud-003",
                    "uri": "ralph://media/aud-003",
                    "mime_type": "audio/mpeg",
                    "title": "clip.mp3",
                    "modality": "audio",
                    "delivery": "resource_reference_replay",
                    "reason": "unknown provider — defaulting to resource_reference_replay delivery",
                    "source_path": "audio/clip.mp3",
                    "cache_path": "",
                    "source_uri": "",
                    "block_type": "",
                },
            ],
        }
    )
    workspace.write(media_session_path("development"), mixed_payload)

    entries = collect_media_entries_for_phase(workspace, "development")

    assert len(entries) == 3, f"Expected 3 entries, got {len(entries)}"

    image_e = next(e for e in entries if e.modality == "image")
    pdf_e = next(e for e in entries if e.modality == "pdf")
    audio_e = next(e for e in entries if e.modality == "audio")

    assert image_e.delivery == "inline_image"
    assert "inline" in image_e.reason

    assert pdf_e.delivery == "typed_block"
    assert pdf_e.block_type == "pdf"
    assert "typed block" in pdf_e.reason

    assert audio_e.delivery == "resource_reference_replay"
    assert audio_e.modality == "audio"
    assert audio_e.uri == "ralph://media/aud-003"


_TINY_AUDIO_BYTES = b"ID3\x03\x00\x00\x00\x00\x00\x00"

_TINY_VIDEO_BYTES = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"


@pytest.mark.integration
def test_gemini_audio_delivers_typed_audio_block(tmp_path: Path) -> None:
    audio_file = tmp_path / "clip.mp3"
    audio_file.write_bytes(_TINY_AUDIO_BYTES)

    server = _build_server(tmp_path, provider="gemini", model_id="gemini-2.0-flash")
    state = _initialize(server, multimodal_client=True)

    result = _tool_call(server, state, str(RalphToolName.READ_MEDIA), {"path": "clip.mp3"})

    assert result.get("isError") is not True, (
        f"read_media should not be an error for Gemini audio, got: {result}"
    )
    content = result.get("content", [])
    assert [block["type"] for block in content] == ["resource_link", "text"]
    block = content[0]
    block_type = block.get("type")
    assert block_type == "resource_link", f"Expected resource_link, got type={block_type!r}"
    assert block["_meta"] == {"modality": "audio", "delivery": "typed_block"}


@pytest.mark.integration
def test_gemini_video_delivers_typed_video_block(tmp_path: Path) -> None:
    video_file = tmp_path / "clip.mp4"
    video_file.write_bytes(_TINY_VIDEO_BYTES)

    server = _build_server(tmp_path, provider="gemini", model_id="gemini-2.0-flash")
    state = _initialize(server, multimodal_client=True)

    result = _tool_call(server, state, str(RalphToolName.READ_MEDIA), {"path": "clip.mp4"})

    assert result.get("isError") is not True, (
        f"read_media should not be an error for Gemini video, got: {result}"
    )
    content = result.get("content", [])
    assert [block["type"] for block in content] == ["resource_link", "text"]
    block = content[0]
    block_type = block.get("type")
    assert block_type == "resource_link", f"Expected resource_link, got type={block_type!r}"
    assert block["_meta"] == {"modality": "video", "delivery": "typed_block"}


def test_gemini_audio_capability_verdict_is_typed_block() -> None:
    gemini_identity = MultimodalModelIdentity(provider="gemini", model_id="gemini-2.0-flash")
    verdict = get_delivery_mode(gemini_identity, "audio")
    assert verdict.delivery == DeliveryMode.TYPED_BLOCK, (
        f"Gemini audio must be TYPED_BLOCK, got {verdict.delivery!r}"
    )
    assert verdict.block_type == "audio", (
        f"Gemini audio block_type must be 'audio', got {verdict.block_type!r}"
    )
    assert verdict.is_supported(), "Gemini audio must be marked as supported"


def test_gemini_video_capability_verdict_is_typed_block() -> None:
    gemini_identity = MultimodalModelIdentity(provider="gemini", model_id="gemini-2.0-flash")
    verdict = get_delivery_mode(gemini_identity, "video")
    assert verdict.delivery == DeliveryMode.TYPED_BLOCK, (
        f"Gemini video must be TYPED_BLOCK, got {verdict.delivery!r}"
    )
    assert verdict.block_type == "video", (
        f"Gemini video block_type must be 'video', got {verdict.block_type!r}"
    )
    assert verdict.is_supported(), "Gemini video must be marked as supported"


@pytest.mark.integration
def test_openai_audio_returns_explicit_unsupported_error(tmp_path: Path) -> None:
    audio_file = tmp_path / "meeting.mp3"
    audio_file.write_bytes(_TINY_AUDIO_BYTES)

    server = _build_server(tmp_path, provider="openai", model_id="gpt-4o")
    state = _initialize(server, multimodal_client=True)

    result = _tool_call(server, state, str(RalphToolName.READ_MEDIA), {"path": "meeting.mp3"})

    assert result.get("isError") is True, (
        f"read_media must return isError=True for OpenAI audio (unsupported modality), "
        f"got: {result}"
    )
    content = result.get("content", [])
    assert len(content) >= 1
    error_text = str(content[0].get("text", ""))
    assert "audio" in error_text.lower() or "unsupported" in error_text.lower(), (
        f"Error must mention 'audio' or 'unsupported', got: {error_text!r}"
    )


@pytest.mark.integration
def test_openai_pdf_returns_explicit_unsupported_error(tmp_path: Path) -> None:
    pdf_file = tmp_path / "report.pdf"
    pdf_file.write_bytes(_TINY_PDF_BYTES)

    server = _build_server(tmp_path, provider="openai", model_id="gpt-4o")
    state = _initialize(server, multimodal_client=True)

    result = _tool_call(server, state, str(RalphToolName.READ_MEDIA), {"path": "report.pdf"})

    assert result.get("isError") is True, (
        f"read_media must return isError=True for OpenAI PDF (unsupported modality), got: {result}"
    )
    content = result.get("content", [])
    assert len(content) >= 1
    error_text = str(content[0].get("text", ""))
    assert "pdf" in error_text.lower() or "unsupported" in error_text.lower(), (
        f"Error must mention 'pdf' or 'unsupported', got: {error_text!r}"
    )


def test_openai_unsupported_modality_verdicts_are_explicit() -> None:
    openai_identity = MultimodalModelIdentity(provider="openai", model_id="gpt-4o")
    for modality in ("audio", "video", "pdf", "document"):
        verdict = get_delivery_mode(openai_identity, modality)
        assert verdict.delivery == DeliveryMode.UNSUPPORTED, (
            f"OpenAI {modality!r} must be UNSUPPORTED, got {verdict.delivery!r}"
        )
        assert not verdict.is_supported(), f"OpenAI {modality!r} must not be marked as supported"
        assert verdict.reason, f"OpenAI {modality!r} unsupported verdict must include a reason"


_TINY_DOCX_BYTES = b"PK\x03\x04" + b"\x14\x00" * 25


@pytest.mark.integration
def test_claude_docx_round_trip_preserves_typed_document_or_replay_delivery(
    tmp_path: Path,
) -> None:
    docx_file = tmp_path / "report.docx"
    docx_file.write_bytes(_TINY_DOCX_BYTES)

    server = _build_server(tmp_path, provider="claude", model_id="claude-3-5-sonnet-20241022")
    state = _initialize(server, multimodal_client=True)

    result = _tool_call(server, state, str(RalphToolName.READ_MEDIA), {"path": "report.docx"})

    assert result.get("isError") is not True, (
        f"read_media must not return an error for Claude DOCX, got: {result}"
    )
    content = result.get("content", [])
    assert [block["type"] for block in content] == ["resource_link", "text"], content
    block = content[0]
    block_type = block.get("type")
    assert block_type == "resource_link", (
        f"DOCX must be delivered as a resource_link, got type={block_type!r}. "
        "Text flattening is not acceptable."
    )
    assert block["_meta"] == {"modality": "document", "delivery": "typed_block"}
    uri = str(block.get("uri", ""))
    assert uri.startswith("ralph://media/"), (
        f"resource_link must use ralph://media/ handle, got: {uri!r}"
    )
