from __future__ import annotations

from typing import TypeGuard
from urllib.parse import urlsplit

RESOURCE_LINK_TYPE = "resource_link"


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


def is_absolute_uri(value: object) -> TypeGuard[str]:
    if not isinstance(value, str):
        return False
    try:
        return bool(urlsplit(value).scheme)
    except ValueError:
        return False
