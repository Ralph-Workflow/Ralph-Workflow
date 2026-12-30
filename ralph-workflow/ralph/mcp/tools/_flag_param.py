from __future__ import annotations

from typing import TYPE_CHECKING

from ralph.mcp.tools.invalid_params_error import InvalidParamsError

if TYPE_CHECKING:
    from collections.abc import Mapping


def flag_param(params: Mapping[str, object], name: str, *, prefix: str = "") -> bool:
    value = params.get(name, False)
    said = value.lower() if isinstance(value, str) else value
    if said in (True, "true"):
        return True
    if said in (False, "false"):
        return False
    raise InvalidParamsError(f"{prefix}'{name}' must be true or false")


__all__ = ["flag_param"]
