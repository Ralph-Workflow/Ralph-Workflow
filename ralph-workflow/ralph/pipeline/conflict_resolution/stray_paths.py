from __future__ import annotations

__all__ = ["is_ralph_workspace_path"]

_RALPH_WORKSPACE_PREFIX = ".agent/"


def is_ralph_workspace_path(path: str) -> bool:
    normalised = path.strip().removeprefix("./")
    return normalised == ".agent" or normalised.startswith(_RALPH_WORKSPACE_PREFIX)
