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
    parsed: object = json.loads(value, strict=False)
    return parsed


def _python_literal(value: str) -> object:
    parsed: object = ast.literal_eval(value)
    return parsed


def list_written_as_text(text: str) -> list[object] | None:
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


def strings_written_as_list(text: str) -> list[str] | None:
    values = list_written_as_text(text.strip())
    if values is None:
        return None
    strings = [value for value in values if isinstance(value, str)]
    return strings if len(strings) == len(values) else None


def starts_like_a_list(text: str) -> bool:
    return _QUOTED_LIST_START.match(text.strip()) is not None


def _json_text(tokens: list[str]) -> str:
    return json.dumps(tokens, ensure_ascii=False)


def _as_text(value: object) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def require_strings(values: list[object], *, field_name: str, hint: str = "") -> list[str]:
    tokens = [value for value in values if isinstance(value, str)]
    if len(tokens) != len(values):
        corrected = _json_text([_as_text(value) for value in values])
        raise InvalidParamsError(
            f'{field_name!r} must be a list of strings, for example ["-n", "5"]. '
            f'Use "{field_name}": {corrected}.{hint}'
        )
    return tokens


def _command_tokens(text: str, field_name: str) -> list[str] | None:
    values = list_written_as_text(text)
    if not values or (len(values) == 1 and _ONE_LINE_SHELL_TEST.match(text)):
        return None
    return require_strings(values, field_name=field_name)


def _args_tokens(text: str) -> list[str] | None:
    literal = _json_text([text])
    hint = f' To pass this text as one literal argument, use "args": {literal}.'
    values = list_written_as_text(text)
    if values is not None:
        return require_strings(values, field_name="args", hint=hint)
    if _QUOTED_LIST_START.match(text):
        raise InvalidParamsError(
            "'args' starts like a list but is not a complete one. Pass a list of strings, "
            f'for example ["-n", "5"], or one string such as "-n 5".{hint}'
        )
    return None


def decode_stringified_argv(params: Mapping[str, object]) -> Mapping[str, object]:
    decoded = dict(params)
    for key in LIST_ARGUMENTS_ACCEPTED_AS_TEXT:
        value = params.get(key)
        if not isinstance(value, str):
            continue
        text = value.strip()
        tokens = _command_tokens(text, key) if key in _COMMAND_KEYS else _args_tokens(text)
        if tokens is not None:
            decoded[key] = tokens
    return decoded
