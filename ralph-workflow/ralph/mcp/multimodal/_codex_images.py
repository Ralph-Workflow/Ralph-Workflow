from __future__ import annotations

from packaging.version import InvalidVersion, Version

from ralph.mcp.tools.client_tool_names import connected_client_prefix
from ralph.mcp.tools.names import READ_MEDIA_TOOL

CODEX_MCP_CLIENT_NAME = "codex-mcp-client"
OLDEST_CODEX_WITH_MCP_IMAGES = "0.152.0"
UNKNOWN_CODEX_VERSION = "unknown"

_CODEX_TRANSPORT = "codex"


def _codex_shows_mcp_images(version: str) -> bool:
    try:
        return Version(version) >= Version(OLDEST_CODEX_WITH_MCP_IMAGES)
    except InvalidVersion:
        return False


def codex_version_from_user_agent(user_agent: str | None) -> str | None:
    name, _, version = (user_agent or "").split(" ", 1)[0].partition("/")
    return version if name == CODEX_MCP_CLIENT_NAME and version else None


def codex_image_refusal(
    subject: str, *, transport: str | None, client_version: str | None
) -> str | None:
    if transport != _CODEX_TRANSPORT and client_version is None:
        return None
    version = client_version or UNKNOWN_CODEX_VERSION
    if _codex_shows_mcp_images(version):
        return None
    if version == UNKNOWN_CODEX_VERSION:
        cause = "Ralph cannot tell which Codex CLI is connected (version unknown)"
        remedy = ""
    else:
        cause = f"the connected Codex CLI (version {version}) is not known to accept MCP images"
        remedy = (
            " To receive images, the user must upgrade Codex to "
            f"{OLDEST_CODEX_WITH_MCP_IMAGES} or later and start a new run."
        )
    return (
        f"{subject} is not available: {cause}, and an older Codex can fail the whole turn on "
        "an image. Do not retry: every read of this image or its handle gives this answer. Use "
        f"{READ_MEDIA_TOOL.with_prefix(tool_name_prefix=connected_client_prefix())} with format='metadata' for its size, sha256 and, for a PNG, pixel "
        f"dimensions, and continue without seeing it.{remedy}"
    )
