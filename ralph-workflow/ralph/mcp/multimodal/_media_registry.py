from __future__ import annotations

import contextlib
import json
from typing import TYPE_CHECKING

from ralph.checked_accessors import as_object_dict
from ralph.prompts.debug_dump import media_registry_path

if TYPE_CHECKING:
    from ralph.workspace import Workspace


def registry_payload(workspace: Workspace) -> dict[str, object]:
    with contextlib.suppress(
        TypeError, OSError, RuntimeError, ValueError, KeyError, AttributeError
    ):
        payload: object = json.loads(workspace.read(media_registry_path()))
        return as_object_dict(payload)
    return {}


def registry_rows(payload: dict[str, object]) -> list[dict[str, str]]:
    rows = payload.get("artifacts")
    if not isinstance(rows, list):
        return []
    return [
        {str(key): str(value) for key, value in row.items()}
        for row in rows
        if isinstance(row, dict)
    ]


__all__ = ["registry_payload", "registry_rows"]
