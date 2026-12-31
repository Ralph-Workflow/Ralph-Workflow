from __future__ import annotations

from ralph.mcp.artifacts._half_character import half_character_in
from ralph.mcp.tools.invalid_params_error import InvalidParamsError


def require_whole_characters(name: str, text: str) -> str:
    half = half_character_in(text)
    if half is None:
        return text
    raise InvalidParamsError(
        f"{name} has {half}. It cannot be saved as UTF-8, so nothing was written. Send the text "
        "again without it, or with the whole character."
    )


__all__ = ["require_whole_characters"]
