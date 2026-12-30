from __future__ import annotations

import os
from pathlib import Path

from ralph.mcp.tools.invalid_params_error import InvalidParamsError


def require_same_value(first: tuple[str, object], second: tuple[str, object]) -> None:
    if not is_same_value(first[1], second[1]):
        raise different_values(first[0], second[0])


def different_values(first: str, second: str) -> InvalidParamsError:
    return InvalidParamsError(f"{first} and {second} have different values. Give only one of them.")


def is_same_value(first: object, second: object) -> bool:
    return _plain(first) == _plain(second)


def is_same_path(first: object, second: object, folder: Path | None) -> bool:
    if not isinstance(first, str) or not isinstance(second, str):
        return is_same_value(first, second)
    if first == second or folder is None or "\0" in first + second:
        return Path(first) == Path(second)
    return os.path.realpath(folder / first) == os.path.realpath(folder / second)


def _plain(value: object) -> object:
    return str(value).lower() if isinstance(value, bool | int) else value


__all__ = ["different_values", "is_same_path", "is_same_value", "require_same_value"]
