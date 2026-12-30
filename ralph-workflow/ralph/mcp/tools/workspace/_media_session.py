from __future__ import annotations

from typing import TYPE_CHECKING

from ralph._typed_attrs import read_attr
from ralph.mcp.multimodal.resources import MediaManifest
from ralph.mcp.tools.workspace._media_io import _load_artifact_bytes

if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.workspace import Workspace


def _get_media_manifest(session: object) -> MediaManifest | None:
    raw: object = read_attr(session, "media_manifest", None)
    if isinstance(raw, MediaManifest):
        return raw
    return None


def _workspace_artifact_loader(
    workspace: Workspace,
    cache_path: str,
    source_path: str,
) -> Callable[[], bytes | None]:

    def _loader() -> bytes | None:
        return _load_artifact_bytes(workspace, cache_path, source_path)

    return _loader
