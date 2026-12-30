from __future__ import annotations

from typing import TYPE_CHECKING

from ralph.mcp.tools.invalid_params_error import InvalidParamsError

if TYPE_CHECKING:
    from collections.abc import Mapping


def optional_text_param(params: Mapping[str, object], name: str, *, prefix: str = "") -> str | None:
    value = params.get(name)
    if value is None or isinstance(value, str):
        return value
    raise InvalidParamsError(f"'{prefix}{name}' must be a string, not {type(value).__name__}")


__all__ = ["optional_text_param"]
