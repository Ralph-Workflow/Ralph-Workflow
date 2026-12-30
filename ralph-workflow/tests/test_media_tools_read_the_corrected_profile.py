from __future__ import annotations

from pathlib import Path

from ralph.mcp.multimodal.artifacts import MODALITY_IMAGE
from ralph.mcp.multimodal.capabilities import (
    CapabilityVerdict,
    DeliveryMode,
    MultimodalModelIdentity,
    ResolvedCapabilityProfile,
)
from ralph.mcp.tools.coordination import ImageContent
from ralph.mcp.tools.workspace._media_handlers import handle_read_media
from ralph.workspace.fs import FsWorkspace
from tests.mock_session_with_manifest import MockSessionWithManifest

_MEDIA_READ_CAPABILITY = "media.read"
_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR"
    b"\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00"
    b"\x1f\x15\xc4\x89"
    b"\x00\x00\x00\nIDAT"
    b"\x78\x9c\x62\x00\x01\x00\x00\x05\x00\x01"
    b"\x0d\x0a\x2d\xb4"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)
_CODEX = MultimodalModelIdentity(provider="openai", model_id="gpt-5", transport="codex")


RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_stale_stored_profile_cannot_reopen_the_inline_path": (
        "Codex 0.180.0 was given images through an MCP server and described their pixels, "
        "so Ralph withholds them only from a Codex older than 0.152.0 or of unknown version"
    ),
}


def test_a_stored_profile_without_the_cli_still_gives_codex_its_image(tmp_path: Path) -> None:
    (tmp_path / "tiny.png").write_bytes(_PNG_BYTES)
    session = MockSessionWithManifest(_MEDIA_READ_CAPABILITY, model_identity=_CODEX)
    session.codex_client_version = "0.180.0"
    session.capability_profile = ResolvedCapabilityProfile(
        identity=MultimodalModelIdentity(provider="openai", model_id="gpt-5", transport=None),
        verdicts={
            MODALITY_IMAGE: CapabilityVerdict(
                modality=MODALITY_IMAGE,
                delivery=DeliveryMode.INLINE_IMAGE,
                provider="openai",
                model_id="gpt-5",
                reason="serialised before the CLI was known",
            )
        },
    )

    result = handle_read_media(session, FsWorkspace(tmp_path), {"path": "tiny.png"})

    assert result.is_error is False
    assert [b for b in result.content if isinstance(b, ImageContent)], result.content


def test_a_capable_caller_still_gets_its_inline_image(tmp_path: Path) -> None:
    (tmp_path / "tiny.png").write_bytes(_PNG_BYTES)
    claude = MultimodalModelIdentity(
        provider="claude", model_id="claude-opus-5", transport="claude"
    )
    session = MockSessionWithManifest(_MEDIA_READ_CAPABILITY, model_identity=claude)

    result = handle_read_media(session, FsWorkspace(tmp_path), {"path": "tiny.png"})

    assert [b for b in result.content if isinstance(b, ImageContent)], result.content
