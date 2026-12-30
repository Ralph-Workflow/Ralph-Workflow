from __future__ import annotations

import ast
import json
import re
from typing import TYPE_CHECKING, Final, cast

from ralph.mcp.tools.coordination import InvalidParamsError

if TYPE_CHECKING:
    from collections.abc import Mapping

_COMMAND_KEYS = ("command", "argv")
LIST_ARGUMENTS_ACCEPTED_AS_TEXT = (*_COMMAND_KEYS, "args")
_QUOTED_LIST_START: Final = re.compile(r"""\[\s*["']""")
_ONE_LINE_SHELL_TEST: Final = re.compile(r"\[[ \t]+\S")


def _json_value(value: str) -> object:
    parsed: object = json.loads(value)
    return parsed


def _python_literal(value: str) -> object:
    parsed: object = ast.literal_eval(value)
    return parsed


def _list_written_as_text(text: str) -> list[object] | None:
    if not (text.startswith("[") and text.endswith("]")):
        return None
    for decode in (_json_value, _python_literal):
        try:
            decoded = decode(text)
        except (ValueError, SyntaxError, TypeError, RecursionError, MemoryError):
            continue
        if isinstance(decoded, list):
            return cast("list[object]", decoded)
    return None


def _string_tokens(values: list[object]) -> list[str] | None:
    tokens = [value for value in values if isinstance(value, str)]
    return tokens if len(tokens) == len(values) else None


def _command_tokens(text: str) -> list[str] | None:
    values = _list_written_as_text(text)
    if not values or (len(values) == 1 and _ONE_LINE_SHELL_TEST.match(text)):
        return None
    return _string_tokens(values)


def _args_tokens(text: str) -> list[str] | None:
    values = _list_written_as_text(text)
    tokens = None if values is None else _string_tokens(values)
    if tokens is None and (values is not None or _QUOTED_LIST_START.match(text)):
        raise InvalidParamsError(
            "'args' looks like a list but is not a complete list of strings. Write numbers as "
            'text, for example ["-n", "5"], or pass one string such as "-n 5".'
        )
    return tokens


def decode_stringified_argv(params: Mapping[str, object]) -> Mapping[str, object]:
    decoded = dict(params)
    for key in LIST_ARGUMENTS_ACCEPTED_AS_TEXT:
        value = params.get(key)
        if not isinstance(value, str):
            continue
        read = _command_tokens if key in _COMMAND_KEYS else _args_tokens
        tokens = read(value.strip())
        if tokens is not None:
            decoded[key] = tokens
    return decoded
