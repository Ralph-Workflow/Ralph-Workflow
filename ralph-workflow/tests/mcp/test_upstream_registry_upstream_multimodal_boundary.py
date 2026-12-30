from __future__ import annotations

import base64
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

import pytest
from loguru import logger

from ralph.mcp.multimodal.resources import MediaManifest, parse_media_uri
from ralph.mcp.upstream.client import HttpUpstreamClient
from ralph.mcp.upstream.config import UpstreamMcpServer
from ralph.mcp.upstream.models import UpstreamCallError
from ralph.mcp.upstream.registry import UpstreamRegistry

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "TestUpstreamMultimodalBoundary block counts": (
        "OpenCode drops resource_link blocks, so a text block after each link now says "
        "what the file is and how to open it; the block list is asserted in full"
    ),
    "TestUpstreamMultimodalBoundary": (
        "resource_reference and the bare media names are not MCP content types, so "
        "every client rejected the whole result; the MCP specification defines "
        "resource_link for a handle, with extra data under _meta"
    ),
}


@pytest.fixture(autouse=True)
def _reset_loguru() -> Iterator[None]:
    logger.remove()
    yield
    logger.remove()


class TestUpstreamMultimodalBoundary:
    def _make_http_client(
        self, server: UpstreamMcpServer, responses: list[dict[str, object]]
    ) -> HttpUpstreamClient:
        responses_copy = list(responses)
        index = {"value": 0}

        def caller(method: str, params: dict[str, object]) -> dict[str, object]:
            idx = index["value"]
            index["value"] += 1
            if idx < len(responses_copy):
                return responses_copy[idx]
            return {}

        return HttpUpstreamClient(server, caller=caller)

    def test_upstream_image_content_block_normalized_to_resource_reference(self) -> None:
        server = UpstreamMcpServer(name="image_server", transport="http", url="http://unused")
        client = self._make_http_client(
            server,
            [
                {
                    "tools": [
                        {
                            "name": "get_screenshot",
                            "description": "Screenshot",
                            "inputSchema": {},
                        }
                    ]
                },
                {
                    "content": [
                        {"type": "text", "text": "Loading..."},
                        {
                            "type": "image",
                            "data": "SGVsbG8gV29ybGQ=",
                            "mimeType": "image/png",
                        },
                    ]
                },
            ],
        )

        registry = UpstreamRegistry.build(
            [server],
            client_factory=lambda srv: client,
        )

        class _FakeSession:
            media_manifest = MediaManifest()

        result = registry.call_tool(
            "ralph_upstream__image_server__get_screenshot", {}, session=_FakeSession()
        )

        content = result.get("content", [])
        types = [block["type"] for block in content]
        assert types == ["text", "image", "resource_link", "text"]
        assert content[1]["data"] == "SGVsbG8gV29ybGQ="
        assert str(content[2].get("uri", "")).startswith("ralph://media/")

    def test_upstream_video_content_block_normalized_to_resource_reference(self) -> None:
        server = UpstreamMcpServer(name="media_server", transport="http", url="http://unused")
        client = self._make_http_client(
            server,
            [
                {"tools": [{"name": "get_clip", "description": "Video clip", "inputSchema": {}}]},
                {
                    "content": [
                        {
                            "type": "video",
                            "data": "SGVsbG8gV29ybGQ=",
                            "mimeType": "video/mp4",
                        }
                    ]
                },
            ],
        )

        registry = UpstreamRegistry.build(
            [server],
            client_factory=lambda srv: client,
        )

        class _FakeSession:
            media_manifest = MediaManifest()

        result = registry.call_tool(
            "ralph_upstream__media_server__get_clip", {}, session=_FakeSession()
        )

        content = result.get("content", [])
        assert [block["type"] for block in content] == ["resource_link", "text"]
        block = content[0]
        assert block.get("type") == "resource_link"
        assert block["_meta"]["modality"] == "video"
        assert block.get("mimeType") == "video/mp4"
        assert str(block.get("uri", "")).startswith("ralph://media/")

    def test_upstream_audio_content_block_normalized_to_resource_reference(self) -> None:
        server = UpstreamMcpServer(name="audio_server", transport="http", url="http://unused")
        client = self._make_http_client(
            server,
            [
                {"tools": [{"name": "get_clip", "description": "Audio", "inputSchema": {}}]},
                {
                    "content": [
                        {
                            "type": "audio",
                            "data": "SGVsbG8gV29ybGQ=",
                            "mimeType": "audio/mpeg",
                        }
                    ]
                },
            ],
        )

        registry = UpstreamRegistry.build(
            [server],
            client_factory=lambda srv: client,
        )

        class _FakeSession:
            media_manifest = MediaManifest()

        result = registry.call_tool(
            "ralph_upstream__audio_server__get_clip", {}, session=_FakeSession()
        )

        content = result.get("content", [])
        assert [block["type"] for block in content] == ["resource_link", "text"]
        block = content[0]
        assert block.get("type") == "resource_link"
        assert block["_meta"]["modality"] == "audio"
        assert block.get("mimeType") == "audio/mpeg"

    def test_upstream_pdf_content_block_normalized_to_resource_reference(self) -> None:
        server = UpstreamMcpServer(name="pdf_server", transport="http", url="http://unused")
        client = self._make_http_client(
            server,
            [
                {"tools": [{"name": "get_doc", "description": "PDF", "inputSchema": {}}]},
                {
                    "content": [
                        {
                            "type": "pdf",
                            "data": "SGVsbG8gV29ybGQ=",
                            "mimeType": "application/pdf",
                        }
                    ]
                },
            ],
        )

        registry = UpstreamRegistry.build(
            [server],
            client_factory=lambda srv: client,
        )

        class _FakeSession:
            media_manifest = MediaManifest()

        result = registry.call_tool(
            "ralph_upstream__pdf_server__get_doc", {}, session=_FakeSession()
        )

        content = result.get("content", [])
        assert [block["type"] for block in content] == ["resource_link", "text"]
        block = content[0]
        assert block.get("type") == "resource_link"
        assert block["_meta"]["modality"] == "pdf"
        assert block.get("mimeType") == "application/pdf"

    def test_upstream_document_content_block_normalized_to_resource_reference(self) -> None:
        server = UpstreamMcpServer(name="doc_server", transport="http", url="http://unused")
        client = self._make_http_client(
            server,
            [
                {"tools": [{"name": "get_file", "description": "Document", "inputSchema": {}}]},
                {
                    "content": [
                        {
                            "type": "document",
                            "data": "SGVsbG8gV29ybGQ=",
                            "mimeType": (
                                "application/vnd.openxmlformats-officedocument"
                                ".wordprocessingml.document"
                            ),
                        }
                    ]
                },
            ],
        )

        registry = UpstreamRegistry.build(
            [server],
            client_factory=lambda srv: client,
        )

        class _FakeSession:
            media_manifest = MediaManifest()

        result = registry.call_tool(
            "ralph_upstream__doc_server__get_file", {}, session=_FakeSession()
        )

        content = result.get("content", [])
        assert [block["type"] for block in content] == ["resource_link", "text"]
        block = content[0]
        assert block.get("type") == "resource_link"
        assert block["_meta"]["modality"] == "document"

    def test_upstream_uri_backed_image_preserves_upstream_uri(self) -> None:
        server = UpstreamMcpServer(name="uri_server", transport="http", url="http://unused")
        upstream_uri = "https://example.com/screenshot.png"
        client = self._make_http_client(
            server,
            [
                {"tools": [{"name": "screenshot", "description": "Screenshot", "inputSchema": {}}]},
                {
                    "content": [
                        {
                            "type": "image",
                            "uri": upstream_uri,
                            "mimeType": "image/png",
                        }
                    ]
                },
            ],
        )

        registry = UpstreamRegistry.build(
            [server],
            client_factory=lambda srv: client,
        )

        result = registry.call_tool("ralph_upstream__uri_server__screenshot", {})

        content = result.get("content", [])
        assert [block["type"] for block in content] == ["resource_link", "text"]
        block = content[0]
        assert block.get("type") == "resource_link"
        assert block.get("uri") == upstream_uri

    def test_upstream_embedded_image_stored_in_session_manifest(self) -> None:
        server = UpstreamMcpServer(name="img_server", transport="http", url="http://unused")
        client = self._make_http_client(
            server,
            [
                {"tools": [{"name": "screenshot", "description": "Screenshot", "inputSchema": {}}]},
                {
                    "content": [
                        {
                            "type": "image",
                            "data": "SGVsbG8gV29ybGQ=",
                            "mimeType": "image/png",
                        }
                    ]
                },
            ],
        )

        registry = UpstreamRegistry.build(
            [server],
            client_factory=lambda srv: client,
        )

        class _FakeSession:
            media_manifest = MediaManifest()

        session = _FakeSession()
        result = registry.call_tool("ralph_upstream__img_server__screenshot", {}, session=session)

        content = result.get("content", [])
        assert [block["type"] for block in content] == ["image", "resource_link", "text"]
        block = content[1]
        assert block.get("type") == "resource_link"
        uri = str(block.get("uri", ""))
        assert uri.startswith("ralph://media/")

        artifact_id = parse_media_uri(uri)
        assert artifact_id is not None
        entry = session.media_manifest.get(artifact_id)
        assert entry is not None
        assert entry.raw_bytes == base64.b64decode("SGVsbG8gV29ybGQ=")

    def test_upstream_unknown_block_type_raises_error(self) -> None:
        server = UpstreamMcpServer(name="bad_server", transport="http", url="http://unused")
        client = self._make_http_client(
            server,
            [
                {"tools": [{"name": "bad_tool", "description": "Bad", "inputSchema": {}}]},
                {"content": [{"type": "binary_blob", "data": "SGVsbG8="}]},
            ],
        )

        registry = UpstreamRegistry.build(
            [server],
            client_factory=lambda srv: client,
        )

        with pytest.raises(UpstreamCallError) as exc_info:
            registry.call_tool("ralph_upstream__bad_server__bad_tool", {})

        error_message = str(exc_info.value)
        assert "binary_blob" in error_message
        assert "Accepted types" in error_message

    def test_upstream_media_block_missing_uri_and_data_raises_error(self) -> None:
        server = UpstreamMcpServer(name="bad_server", transport="http", url="http://unused")
        client = self._make_http_client(
            server,
            [
                {"tools": [{"name": "bad_tool", "description": "Bad", "inputSchema": {}}]},
                {"content": [{"type": "image", "mimeType": "image/png"}]},
            ],
        )

        registry = UpstreamRegistry.build(
            [server],
            client_factory=lambda srv: client,
        )

        with pytest.raises(UpstreamCallError) as exc_info:
            registry.call_tool("ralph_upstream__bad_server__bad_tool", {})

        assert "cannot normalize" in str(exc_info.value)

    def test_upstream_mime_modality_mismatch_raises_error(self) -> None:
        server = UpstreamMcpServer(name="mismatch_server", transport="http", url="http://unused")
        client = self._make_http_client(
            server,
            [
                {"tools": [{"name": "bad_tool", "description": "Bad", "inputSchema": {}}]},
                {
                    "content": [
                        {
                            "type": "image",
                            "data": "SGVsbG8gV29ybGQ=",
                            "mimeType": "audio/mpeg",
                        }
                    ]
                },
            ],
        )

        registry = UpstreamRegistry.build(
            [server],
            client_factory=lambda srv: client,
        )

        with pytest.raises(UpstreamCallError) as exc_info:
            registry.call_tool("ralph_upstream__mismatch_server__bad_tool", {})

        error_message = str(exc_info.value)
        assert "inconsistent" in error_message or "derived modality" in error_message

    def test_upstream_mixed_modalities_in_single_response(self) -> None:
        server = UpstreamMcpServer(name="mix_server", transport="http", url="http://unused")
        client = self._make_http_client(
            server,
            [
                {"tools": [{"name": "mix", "description": "Mixed", "inputSchema": {}}]},
                {
                    "content": [
                        {"type": "text", "text": "caption"},
                        {"type": "image", "data": "SGVsbG8=", "mimeType": "image/png"},
                        {"type": "audio", "data": "V29ybGQ=", "mimeType": "audio/mpeg"},
                    ]
                },
            ],
        )

        registry = UpstreamRegistry.build(
            [server],
            client_factory=lambda srv: client,
        )

        class _FakeSession:
            media_manifest = MediaManifest()

        result = registry.call_tool("ralph_upstream__mix_server__mix", {}, session=_FakeSession())

        content = result.get("content", [])
        types = [block["type"] for block in content]
        assert types == ["text", "image", "resource_link", "text", "resource_link", "text"]
        rr_blocks = [b for b in content if b.get("type") == "resource_link"]
        assert len(rr_blocks) == 2
        modalities = {b["_meta"]["modality"] for b in rr_blocks}
        assert modalities == {"image", "audio"}

    def test_upstream_embedded_image_in_content_list_normalized(self) -> None:
        server = UpstreamMcpServer(name="mixed_server", transport="http", url="http://unused")
        client = self._make_http_client(
            server,
            [
                {
                    "tools": [
                        {"name": "get_mixed", "description": "Mixed content", "inputSchema": {}}
                    ]
                },
                {
                    "content": [
                        {"type": "text", "text": "Here is your result"},
                        {
                            "type": "image",
                            "data": "SGVsbG8gV29ybGQ=",
                            "mimeType": "image/png",
                        },
                    ]
                },
            ],
        )

        registry = UpstreamRegistry.build(
            [server],
            client_factory=lambda srv: client,
        )

        class _FakeSession:
            media_manifest = MediaManifest()

        result = registry.call_tool(
            "ralph_upstream__mixed_server__get_mixed", {}, session=_FakeSession()
        )

        content = result.get("content", [])
        types = [block["type"] for block in content]
        assert types == ["text", "image", "resource_link", "text"]
        assert content[0].get("text") == "Here is your result"
        assert content[1]["data"] == "SGVsbG8gV29ybGQ="
        assert str(content[2].get("uri", "")).startswith("ralph://media/")

    def test_upstream_text_only_content_passthrough_works(self) -> None:
        server = UpstreamMcpServer(name="text_server", transport="http", url="http://unused")
        client = self._make_http_client(
            server,
            [
                {"tools": [{"name": "echo", "description": "Echo text", "inputSchema": {}}]},
                {"content": [{"type": "text", "text": "hello world"}]},
            ],
        )

        registry = UpstreamRegistry.build(
            [server],
            client_factory=lambda srv: client,
        )

        result = registry.call_tool("ralph_upstream__text_server__echo", {})

        assert isinstance(result, dict)
        content = result.get("content", [])
        assert len(content) == 1
        assert content[0].get("type") == "text"
        assert content[0].get("text") == "hello world"

    def test_upstream_tool_without_content_field_succeeds(self) -> None:
        server = UpstreamMcpServer(name="minimal_server", transport="http", url="http://unused")
        client = self._make_http_client(
            server,
            [
                {"tools": [{"name": "ping", "description": "Ping", "inputSchema": {}}]},
                {"result": "pong"},
            ],
        )

        registry = UpstreamRegistry.build(
            [server],
            client_factory=lambda srv: client,
        )

        result = registry.call_tool("ralph_upstream__minimal_server__ping", {})
        assert result == {"result": "pong"}

    def test_upstream_tool_with_empty_content_succeeds(self) -> None:
        server = UpstreamMcpServer(name="empty_server", transport="http", url="http://unused")
        client = self._make_http_client(
            server,
            [
                {"tools": [{"name": "noop", "description": "No-op", "inputSchema": {}}]},
                {"content": []},
            ],
        )

        registry = UpstreamRegistry.build(
            [server],
            client_factory=lambda srv: client,
        )

        result = registry.call_tool("ralph_upstream__empty_server__noop", {})
        assert result == {"content": []}

    def test_no_silent_fallback_for_multimodal_content(self) -> None:
        server = UpstreamMcpServer(name="strict_server", transport="http", url="http://unused")
        client = self._make_http_client(
            server,
            [
                {
                    "tools": [
                        {
                            "name": "get_both",
                            "description": "Text and image",
                            "inputSchema": {},
                        }
                    ]
                },
                {
                    "content": [
                        {"type": "text", "text": "see image below"},
                        {
                            "type": "image",
                            "data": "SGVsbG8gV29ybGQ=",
                            "mimeType": "image/png",
                        },
                    ]
                },
            ],
        )

        registry = UpstreamRegistry.build(
            [server],
            client_factory=lambda srv: client,
        )

        class _FakeSession:
            media_manifest = MediaManifest()

        result = registry.call_tool(
            "ralph_upstream__strict_server__get_both", {}, session=_FakeSession()
        )

        content = result.get("content", [])
        text_values = [
            str(b.get("text", ""))
            for b in content
            if isinstance(b, dict) and b.get("type") == "text"
        ]
        assert not any("SGVsbG8gV29ybGQ=" in tv for tv in text_values)
        rr_blocks = [b for b in content if isinstance(b, dict) and b.get("type") == "resource_link"]
        assert len(rr_blocks) == 1
        assert str(rr_blocks[0].get("uri", "")).startswith("ralph://media/")

    def test_embedded_media_without_session_raises_explicit_error(self) -> None:
        server = UpstreamMcpServer(name="embed_server", transport="http", url="http://unused")
        client = self._make_http_client(
            server,
            [
                {"tools": [{"name": "snap", "description": "Snapshot", "inputSchema": {}}]},
                {
                    "content": [
                        {
                            "type": "image",
                            "data": "SGVsbG8gV29ybGQ=",
                            "mimeType": "image/png",
                        }
                    ]
                },
            ],
        )

        registry = UpstreamRegistry.build(
            [server],
            client_factory=lambda srv: client,
        )

        with pytest.raises(UpstreamCallError) as exc_info:
            registry.call_tool("ralph_upstream__embed_server__snap", {})

        error_message = str(exc_info.value)
        assert "no active session" in error_message
        assert "Embedded media requires" in error_message
