from __future__ import annotations

import base64
import json
from itertools import pairwise
from typing import TYPE_CHECKING

import pytest
from mcp.types import CallToolResult, ImageContent, ResourceLink, TextContent

from ralph.config.enums import AgentTransport
from ralph.mcp.multimodal.capabilities import (
    UNKNOWN_IDENTITY,
    MultimodalModelIdentity,
    resolve_capability_profile,
)
from ralph.mcp.multimodal.resources import MediaEntryExtras, new_artifact_id
from ralph.mcp.session_plan import resolve_model_identity
from ralph.mcp.tools.coordination import CapabilityDeniedError
from ralph.mcp.tools.workspace import handle_read_image, handle_read_media
from ralph.mcp.upstream.client import normalize_upstream_content_blocks
from ralph.mcp.upstream.models import UpstreamCallError
from ralph.workspace.fs import FsWorkspace
from tests.mock_session_with_manifest import MockSessionWithManifest

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ralph.mcp.tools.coordination import ToolResult

_IMAGE = b"\x89PNG\r\n\x1a\nimage bytes"
_FLAVOURS: dict[str, MultimodalModelIdentity] = {
    **{
        "antigravity" if transport is AgentTransport.AGY else transport.value: (
            resolve_model_identity(transport)
        )
        for transport in AgentTransport
    },
    "codex with a claude model": MultimodalModelIdentity("anthropic", "claude-opus-5", "codex"),
    "unknown": UNKNOWN_IDENTITY,
    "ccs": MultimodalModelIdentity("ccs", "glm", "claude"),
}
_NON_IMAGE_FILES = ("a report.pdf", "notes.docx", "clip.mp3", "film.mp4")
_IMAGE_READERS = {"read_image": handle_read_image, "read_media": handle_read_media}


def _session(
    identity: MultimodalModelIdentity, codex_version: str | None = "0.180.0"
) -> MockSessionWithManifest:
    return MockSessionWithManifest(
        "media.read",
        model_identity=identity,
        codex_client_version=codex_version if identity.transport == "codex" else None,
    )


def _assert_every_link_is_explained(result: CallToolResult) -> None:
    for block, after in pairwise([*result.content, None]):
        if isinstance(block, ResourceLink):
            assert isinstance(after, TextContent), result.content
            assert block.mimeType is not None
            for fact in (block.name, block.mimeType, str(block.uri), "To "):
                assert fact in after.text


def _upstream_image(session: MockSessionWithManifest, **limits: int) -> CallToolResult:
    result: dict[str, object] = {
        "content": [
            {
                "type": "image",
                "data": base64.b64encode(_IMAGE).decode(),
                "mimeType": "image/png",
                "title": "page.png",
            }
        ]
    }
    normalize_upstream_content_blocks(result, "browser", "screenshot", session, **limits)
    return CallToolResult.model_validate(result)


def _on_the_wire(result: ToolResult) -> CallToolResult:
    return CallToolResult.model_validate_json(json.dumps(result.to_dict()))


def _register(session: MockSessionWithManifest, name: str, mime_type: str, modality: str) -> str:
    return session.media_manifest.add(
        title=name,
        mime_type=mime_type,
        modality=modality,
        raw_bytes=_IMAGE,
        extras=MediaEntryExtras(artifact_id=new_artifact_id()),
    ).uri


@pytest.mark.parametrize("flavour", _FLAVOURS)
@pytest.mark.parametrize("reader", _IMAGE_READERS)
def test_an_image_read_by_path_is_valid_for_every_client(
    tmp_path: Path, flavour: str, reader: str
) -> None:
    (tmp_path / "shot.png").write_bytes(_IMAGE)
    read: Callable[..., ToolResult] = _IMAGE_READERS[reader]
    session = _session(_FLAVOURS[flavour])

    inline = _on_the_wire(read(session, FsWorkspace(tmp_path), {"path": "shot.png"}))
    oversized = _on_the_wire(
        read(session, FsWorkspace(tmp_path), {"path": "shot.png"}, max_inline_bytes=1)
    )

    assert inline.isError is False
    assert oversized.isError is False
    _assert_every_link_is_explained(oversized)


@pytest.mark.parametrize("flavour", _FLAVOURS)
def test_an_image_replayed_by_handle_is_valid_for_every_client(
    tmp_path: Path, flavour: str
) -> None:
    session = _session(_FLAVOURS[flavour])
    uri = _register(session, "shot.png", "image/png", "image")

    replayed = _on_the_wire(handle_read_media(session, FsWorkspace(tmp_path), {"path": uri}))

    assert replayed.isError is False
    assert replayed.content


@pytest.mark.parametrize("flavour", _FLAVOURS)
def test_other_media_is_valid_by_path_and_by_handle_for_every_client(
    tmp_path: Path, flavour: str
) -> None:
    workspace = FsWorkspace(tmp_path)
    for name in _NON_IMAGE_FILES:
        (tmp_path / name).write_bytes(b"media bytes")
        session = _session(_FLAVOURS[flavour])

        first = _on_the_wire(handle_read_media(session, workspace, {"path": name}))
        _assert_every_link_is_explained(first)
        links = [block for block in first.content if isinstance(block, ResourceLink)]
        handles = [str(link.uri) for link in links]
        if not handles:
            assert any(isinstance(block, TextContent) for block in first.content), name
            continue
        assert [link.name for link in links] == [name]

        replayed = _on_the_wire(handle_read_media(session, workspace, {"path": handles[0]}))
        assert replayed.isError is False
        _assert_every_link_is_explained(replayed)
        assert [str(b.uri) for b in replayed.content if isinstance(b, ResourceLink)] == handles


@pytest.mark.parametrize("reader", _IMAGE_READERS)
def test_codex_receives_the_image_it_asks_for(tmp_path: Path, reader: str) -> None:
    (tmp_path / "shot.png").write_bytes(_IMAGE)
    session = _session(_FLAVOURS["codex"])

    result = _on_the_wire(
        _IMAGE_READERS[reader](session, FsWorkspace(tmp_path), {"path": "shot.png"})
    )

    assert len(result.content) == 1
    image = result.content[0]
    assert isinstance(image, ImageContent)
    assert image.mimeType == "image/png"
    assert base64.b64decode(image.data) == _IMAGE


def test_codex_receives_the_image_behind_a_handle(tmp_path: Path) -> None:
    session = _session(_FLAVOURS["codex"])
    uri = _register(session, "shot.png", "image/png", "image")

    result = _on_the_wire(handle_read_media(session, FsWorkspace(tmp_path), {"path": uri}))

    image = result.content[0]
    assert isinstance(image, ImageContent)
    assert base64.b64decode(image.data) == _IMAGE


def test_codex_is_told_what_to_do_with_media_it_cannot_receive(tmp_path: Path) -> None:
    (tmp_path / "report.pdf").write_bytes(b"%PDF-1.4")
    session = _session(_FLAVOURS["codex"])
    uri = _register(session, "report.pdf", "application/pdf", "pdf")

    for path in ("report.pdf", uri):
        result = _on_the_wire(handle_read_media(session, FsWorkspace(tmp_path), {"path": path}))
        text = result.content[0]
        assert result.isError is True
        assert isinstance(text, TextContent)
        assert "not supported" in text.text
        assert "Do not retry" in text.text
        assert "format='metadata'" in text.text


def test_an_image_withheld_by_a_stored_verdict_still_gives_a_valid_link(tmp_path: Path) -> None:
    session = _session(UNKNOWN_IDENTITY)
    payload = resolve_capability_profile(UNKNOWN_IDENTITY)
    verdict = payload.verdicts["image"]
    payload.verdicts["image"] = type(verdict)(
        modality="image", delivery=type(verdict.delivery)("unsupported"), provider="unknown"
    )
    session.capability_profile = payload

    result = _on_the_wire(
        handle_read_image(session, FsWorkspace(tmp_path), {"path": "my shots/größe 1.png"})
    )

    link = result.content[1]
    assert isinstance(link, ResourceLink)
    assert "Do not retry" in "".join(b.text for b in result.content if isinstance(b, TextContent))
    assert " " not in json.loads(link.model_dump_json())["uri"]


@pytest.mark.parametrize("flavour", _FLAVOURS)
@pytest.mark.parametrize("modality", ["image", "audio", "video", "pdf", "document"])
def test_media_from_an_upstream_server_is_valid(modality: str, flavour: str) -> None:
    result: dict[str, object] = {
        "content": [
            {"type": "text", "text": "two files"},
            {"type": modality, "data": base64.b64encode(_IMAGE).decode()},
            {"type": modality, "uri": "https://example.com/file"},
        ]
    }

    normalize_upstream_content_blocks(result, "srv", "tool", _session(_FLAVOURS[flavour]))

    validated = CallToolResult.model_validate(result)
    links = [block for block in validated.content if isinstance(block, ResourceLink)]
    assert len(links) == 2
    _assert_every_link_is_explained(validated)
    assert str(links[0].uri).startswith("ralph://media/")
    assert str(links[1].uri) == "https://example.com/file"


@pytest.mark.parametrize("stated", [{}, {"mimeType": "application/pdf"}])
def test_a_resource_link_from_an_upstream_server_passes_through_explained(
    stated: dict[str, str],
) -> None:
    uri = "https://example.com/a.pdf"
    link = {"type": "resource_link", "uri": uri, "name": "a.pdf", **stated}
    result: dict[str, object] = {"content": [dict(link)]}

    normalize_upstream_content_blocks(result, "srv", "tool")

    validated = CallToolResult.model_validate(result)
    passed, text = validated.content
    assert passed == ResourceLink.model_validate(link)
    assert isinstance(text, TextContent)
    for fact in ("a.pdf", uri, stated.get("mimeType", "type not stated"), "To open it"):
        assert fact in text.text


@pytest.mark.parametrize(
    "block",
    [
        {"type": "text"},
        {"type": "resource_link", "uri": "https://example.com/a.pdf"},
        {"type": "resource_link", "uri": "a.pdf", "name": "a.pdf"},
        {"type": "resource_reference", "uri": "https://example.com/a.pdf"},
        {"type": "pdf", "uri": "a.pdf"},
    ],
)
def test_an_upstream_block_no_client_could_read_is_refused(block: dict[str, object]) -> None:
    result: dict[str, object] = {"content": [block]}

    with pytest.raises(UpstreamCallError, match="srv"):
        normalize_upstream_content_blocks(result, "srv", "tool")


@pytest.mark.parametrize("flavour", _FLAVOURS)
def test_an_upstream_screenshot_reaches_every_client_that_can_show_it(flavour: str) -> None:
    result = _upstream_image(_session(_FLAVOURS[flavour]))

    pictures = [block for block in result.content if isinstance(block, ImageContent)]
    if flavour == "ccs":
        assert pictures == []
    else:
        assert [base64.b64decode(picture.data) for picture in pictures] == [_IMAGE]
    _assert_every_link_is_explained(result)


def test_an_oversized_upstream_image_arrives_as_an_explained_handle(tmp_path: Path) -> None:
    session = _session(UNKNOWN_IDENTITY)

    result = _upstream_image(session, max_inline_bytes=1)

    assert not [block for block in result.content if isinstance(block, ImageContent)]
    _assert_every_link_is_explained(result)
    link, text = result.content
    assert isinstance(text, TextContent)
    assert isinstance(link, ResourceLink)
    assert "call read_media" in text.text
    opened = handle_read_media(session, FsWorkspace(tmp_path), {"path": str(link.uri)})
    assert isinstance(_on_the_wire(opened).content[0], ImageContent)


@pytest.mark.parametrize("version", ["0.147.0", "0.151.9", "0.152.0-alpha.1", "nightly"])
def test_a_codex_not_known_to_take_images_is_told_so_once(tmp_path: Path, version: str) -> None:
    (tmp_path / "shot.png").write_bytes(_IMAGE)
    session = _session(_FLAVOURS["codex"], version)
    uri = _register(session, "shot.png", "image/png", "image")
    workspace = FsWorkspace(tmp_path)

    answers = [
        _on_the_wire(handle_read_image(session, workspace, {"path": "shot.png"})),
        _on_the_wire(handle_read_media(session, workspace, {"path": "shot.png"})),
        _on_the_wire(handle_read_media(session, workspace, {"path": uri})),
        _upstream_image(session),
    ]

    for answer in answers:
        assert not [block for block in answer.content if isinstance(block, ImageContent)]
        text = answer.content[0]
        assert isinstance(text, TextContent)
        for fact in ("not available", "Do not retry", "0.152.0", "format='metadata'"):
            assert fact in text.text
        assert version in text.text


def test_a_codex_of_unknown_version_is_not_told_to_upgrade(tmp_path: Path) -> None:
    (tmp_path / "shot.png").write_bytes(_IMAGE)
    session = _session(_FLAVOURS["codex"], None)

    read = _on_the_wire(handle_read_image(session, FsWorkspace(tmp_path), {"path": "shot.png"}))

    text = read.content[0]
    assert isinstance(text, TextContent)
    for fact in ("not available", "version unknown", "Do not retry", "format='metadata'"):
        assert fact in text.text
    assert "upgrade" not in text.text


@pytest.mark.parametrize("version", ["0.152.0", "0.153.4", "0.180.0", "1.0.0"])
def test_a_codex_known_to_take_images_gets_them(tmp_path: Path, version: str) -> None:
    (tmp_path / "shot.png").write_bytes(_IMAGE)
    session = _session(_FLAVOURS["codex"], version)

    read = _on_the_wire(handle_read_image(session, FsWorkspace(tmp_path), {"path": "shot.png"}))

    assert [type(block) for block in read.content] == [ImageContent]
    assert isinstance(_upstream_image(session).content[0], ImageContent)


def test_an_old_codex_is_recognised_without_a_declared_transport(tmp_path: Path) -> None:
    (tmp_path / "shot.png").write_bytes(_IMAGE)
    session = _session(UNKNOWN_IDENTITY)
    session.codex_client_version = "0.147.0"

    read = _on_the_wire(handle_read_image(session, FsWorkspace(tmp_path), {"path": "shot.png"}))

    assert [type(block) for block in read.content] == [TextContent]


@pytest.mark.parametrize("flavour", _FLAVOURS)
@pytest.mark.parametrize("fmt", ["inline", "metadata"])
def test_read_image_opens_a_handle_as_read_media_does(
    tmp_path: Path, flavour: str, fmt: str
) -> None:
    session = _session(_FLAVOURS[flavour])
    workspace = FsWorkspace(tmp_path)
    for name, mime_type, modality in (
        ("shot.png", "image/png", "image"),
        ("report.pdf", "application/pdf", "pdf"),
    ):
        call: dict[str, object] = {
            "path": _register(session, name, mime_type, modality),
            "format": fmt,
        }

        assert _on_the_wire(handle_read_image(session, workspace, call)) == _on_the_wire(
            handle_read_media(session, workspace, call)
        )


def test_read_image_keeps_the_access_and_version_rules_for_a_handle(tmp_path: Path) -> None:
    old = _session(_FLAVOURS["codex"], "0.147.0")
    uri = _register(old, "shot.png", "image/png", "image")
    refused = _on_the_wire(handle_read_image(old, FsWorkspace(tmp_path), {"path": uri}))
    assert [type(block) for block in refused.content] == [TextContent]

    old.allowed_capability = None
    with pytest.raises(CapabilityDeniedError):
        handle_read_image(old, FsWorkspace(tmp_path), {"path": uri})


def _how_to_view(result: ToolResult) -> str:
    text = _on_the_wire(result).content[0]
    assert isinstance(text, TextContent)
    envelope = json.loads(text.text)
    assert isinstance(envelope["how_to_view"], str)
    return envelope["how_to_view"]


def test_image_metadata_says_how_to_see_the_image(tmp_path: Path) -> None:
    (tmp_path / "shot.png").write_bytes(_IMAGE)
    workspace = FsWorkspace(tmp_path)
    call: dict[str, object] = {"path": "shot.png", "format": "metadata"}
    session = _session(UNKNOWN_IDENTITY)

    for read in _IMAGE_READERS.values():
        advice = _how_to_view(read(session, workspace, call))
        assert "call read_media with path='shot.png' and format='inline'" in advice
        assert "sha256 is a checksum, not a handle" in advice

        large = _how_to_view(read(session, workspace, call, max_inline_bytes=1))
        assert "returns a handle" in large

    uri = _register(session, "shot.png", "image/png", "image")
    by_handle = handle_read_media(session, workspace, {"path": uri, "format": "metadata"})
    assert f"call read_media with path='{uri}' and format='inline'" in _how_to_view(by_handle)


def test_metadata_never_promises_a_view_the_client_cannot_get(tmp_path: Path) -> None:
    (tmp_path / "shot.png").write_bytes(_IMAGE)
    (tmp_path / "report.pdf").write_bytes(b"%PDF-1.4")
    workspace = FsWorkspace(tmp_path)
    old = _session(_FLAVOURS["codex"], "0.147.0")

    image = handle_read_media(old, workspace, {"path": "shot.png", "format": "metadata"})
    assert "not available" in _how_to_view(image)

    pdf = {"path": "report.pdf", "format": "metadata"}
    assert "converts the file" in _how_to_view(handle_read_media(old, workspace, pdf))
    linked = _how_to_view(handle_read_media(_session(UNKNOWN_IDENTITY), workspace, pdf))
    assert "MCP resource reader" in linked


@pytest.mark.parametrize("fmt", ["inline", "metadata"])
@pytest.mark.parametrize("reader", _IMAGE_READERS)
def test_a_handle_made_from_a_checksum_names_the_correct_next_call(
    tmp_path: Path, reader: str, fmt: str
) -> None:
    for made_up, cause in (("e6a8b699" * 8, "sha256"), (new_artifact_id(), "not available")):
        call: dict[str, object] = {"path": f"ralph://media/{made_up}", "format": fmt}

        result = _on_the_wire(
            _IMAGE_READERS[reader](_session(UNKNOWN_IDENTITY), FsWorkspace(tmp_path), call)
        )

        text = result.content[0]
        assert result.isError is True
        assert isinstance(text, TextContent)
        assert cause in text.text
        assert "Call read_media with path set to the file's own path" in text.text
