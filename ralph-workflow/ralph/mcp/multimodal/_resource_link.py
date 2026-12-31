from __future__ import annotations

import re
from typing import TypeGuard
from urllib.parse import urlsplit

from ralph.mcp.tools.client_tool_names import (
    connected_client_prefix,
    name_tools_for_connected_client,
)
from ralph.mcp.tools.names import READ_MEDIA_TOOL

RESOURCE_LINK_TYPE = "resource_link"

_CAPTURE_IDENTITY_PREFIX = "capture:"

_NEW_CAPTURE_ADVICE = (
    "A new media_capture shows the page as it is now, so it can replace a post-change picture, "
    "never a pre-change one. If you cannot capture, report the picture as unavailable."
)

_MADE_FROM_A_SHA256 = re.compile(r"ralph://media/[0-9a-f]{64}")


def resource_link_block(
    *, uri: str, mime_type: str, title: str, modality: str, delivery: str
) -> dict[str, object]:
    return {
        "type": RESOURCE_LINK_TYPE,
        "uri": uri,
        "name": title,
        "title": title,
        "mimeType": mime_type,
        "_meta": {"modality": modality, "delivery": delivery},
    }


def opening_advice(*, uri: str, is_viewable_image: bool) -> str:
    return name_tools_for_connected_client(
        _opening_advice(uri, is_viewable_image=is_viewable_image)
    )


def _opening_advice(uri: str, *, is_viewable_image: bool) -> str:
    if not uri.startswith("ralph://media/"):
        return (
            "To open it, fetch that address with a web or download tool, or with a tool of the "
            "server that returned it. "
            "Ralph holds no copy, so read_media cannot open it."
        )
    if is_viewable_image:
        return "To see it, call read_media with path set to that handle."
    return (
        "To open it, read that handle with your MCP resource reader. read_media only "
        "repeats this link. Without a resource reader, run a command that converts the "
        "source file to text or to PNG images and read those."
    )


def resource_link_text(*, uri: str, mime_type: str, title: str, advice: str) -> str:
    return f"File '{title}' ({mime_type}) is linked here, not included. Handle: {uri}\n{advice}"


def unknown_handle_advice(handle: str) -> str:
    cause = (
        "It is made from a file's sha256, which is a checksum and not a handle. "
        if _MADE_FROM_A_SHA256.fullmatch(handle.strip().lower())
        else ""
    )
    return name_tools_for_connected_client(
        f"{cause}Do not build handles: use one exactly as a read_media result gave it. "
        "Call read_media with path set to the file's own path to view the file."
    )


def unknown_handle_message(uri: str) -> str:
    return (
        f"The handle '{uri}' is not available: Ralph has no record of it. Compare it character "
        "by character with the handle in the result or document that named it. "
        f"{unknown_handle_advice(uri)}"
    )


def expired_handle_message(uri: str, *, kept: int) -> str:
    return name_tools_for_connected_client(
        f"The handle {uri} has expired: Ralph keeps the newest {kept} captures and the newest "
        f"{kept} other media files of a workspace, and this one was removed. Do not repeat this call with the same handle. "
        "If it was a file in the workspace, call read_media with path set to the file's own path. "
        f"If it was a capture: {_NEW_CAPTURE_ADVICE}"
    )


def capture_identity(artifact_id: str) -> str:
    return f"{_CAPTURE_IDENTITY_PREFIX}{artifact_id}"


def is_capture(identity_key: str) -> bool:
    return identity_key.startswith(_CAPTURE_IDENTITY_PREFIX)


def gone_file_message(uri: str, source_path: str, identity_key: str) -> str:
    if is_capture(identity_key):
        return name_tools_for_connected_client(
            f"Ralph's copy of the capture {uri} is gone. "
            f"Do not repeat this call with the same handle. {_NEW_CAPTURE_ADVICE}"
        )
    location = f"path={source_path!r}" if source_path else "path set to the file's own path"
    read_media = READ_MEDIA_TOOL.with_prefix(tool_name_prefix=connected_client_prefix())
    return (
        f"The file behind {uri} is gone: neither Ralph's stored copy nor the original can be read. "
        f"Call {read_media} with {location}; if that file is missing, recreate it first. "
        "Do not repeat this call with the same handle."
    )


def is_absolute_uri(value: object) -> TypeGuard[str]:
    if not isinstance(value, str):
        return False
    try:
        return bool(urlsplit(value).scheme)
    except ValueError:
        return False
