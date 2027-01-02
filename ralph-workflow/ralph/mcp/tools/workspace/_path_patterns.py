from __future__ import annotations

import fnmatch
import json
import re
from functools import lru_cache
from typing import Final

from ralph.checked_accessors import as_object_list
from ralph.mcp.tools._exec_stringified_argv import (
    starts_like_a_list,
    strings_written_as_list,
)
from ralph.mcp.tools.coordination import InvalidParamsError

PATTERN_SYNTAX: Final[str] = "*, ?, ** (any depth), [abc] and {a,b}"
_MAX_ALTERNATIVES: Final[int] = 256
_MAX_LENGTH: Final[int] = 1000
_TOKEN: Final[re.Pattern[str]] = re.compile(
    r"\\(?P<escaped>.)|\[(?P<negation>[!^]?)(?P<set>\]?[^\]/]*)\]|(?P<brace>[{},])|(?P<text>.)",
    re.DOTALL,
)
_CLASS_RANGE: Final[re.Pattern[str]] = re.compile(r".-.", re.DOTALL)
_RANGE: Final[re.Pattern[str]] = re.compile(r"-?\w+\.\.-?\w+")


def path_patterns_param(params: dict[str, object], name: str) -> list[str]:
    value = params.get(name)
    if value is None:
        return []
    if not isinstance(value, str | list):
        raise InvalidParamsError(f"'{name}' must be a list of glob patterns or one pattern")
    written = strings_written_as_list(value) if isinstance(value, str) else None
    if isinstance(value, str) and written is None and starts_like_a_list(value):
        raise InvalidParamsError(
            f"'{name}' starts like a list but is not a complete list of strings: "
            f"{value[:_MAX_LENGTH]!r}. Pass one pattern such as *.py, or a list such as "
            f'["*.py", "*.md"]. To use this text as one pattern, pass [{json.dumps(value)}].'
        )
    given = [value] if isinstance(value, str) else as_object_list(value)
    patterns = [str(item) for item in given] if written is None else written
    for pattern in patterns:
        require_usable_pattern(name, pattern)
    return patterns


def require_usable_pattern(name: str, pattern: str) -> None:
    try:
        _alternatives(pattern)
    except ValueError as exc:
        raise InvalidParamsError(
            f"'{name}' has a path pattern that cannot work: {pattern[:_MAX_LENGTH]!r} {exc}. "
            f"Supported: {PATTERN_SYNTAX}, with a backslash before a character that stands for "
            "itself. Example: '**/*.{py,md}'."
        ) from exc


def match_glob(rel_path: str, pattern: str) -> bool:
    path_parts = rel_path.split("/")
    return any(_match_parts(path_parts, parts) for parts in _alternatives(pattern))


def _match_parts(path_parts: list[str], pattern_parts: tuple[str, ...]) -> bool:
    ending = pattern_parts[1:] if pattern_parts[0] == "**" else pattern_parts
    if not ending or "**" in ending:
        return _match_parts_with_doublestar(path_parts, pattern_parts)
    if len(pattern_parts) == 1:
        return any(fnmatch.fnmatchcase(part, pattern_parts[0]) for part in path_parts)
    if len(path_parts) < len(ending):
        return False
    return all(map(fnmatch.fnmatchcase, path_parts[-len(ending) :], ending))


def _match_parts_with_doublestar(path_parts: list[str], pattern_parts: tuple[str, ...]) -> bool:
    wanted = (*pattern_parts, "*") if pattern_parts[-1] == "**" else pattern_parts
    reached = {0}
    for part in wanted:
        if part == "**":
            reached = set(range(min(reached), len(path_parts) + 1))
        else:
            reached = {
                index + 1
                for index in reached
                if index < len(path_parts) and fnmatch.fnmatchcase(path_parts[index], part)
            }
        if not reached:
            return False
    return len(path_parts) in reached


def _alternatives_uncached(pattern: str) -> tuple[tuple[str, ...], ...]:
    if len(pattern) > _MAX_LENGTH:
        raise ValueError(f"is longer than {_MAX_LENGTH} characters")
    if pattern.startswith("!"):
        raise ValueError("starts with '!'. To leave files out, use exclude without the '!'")
    found = tuple(_parts(text) for text in _expanded(pattern) if text)
    if not found:
        raise ValueError("is empty")
    return found


_alternatives = lru_cache(maxsize=256)(_alternatives_uncached)


def _parts(text: str) -> tuple[str, ...]:
    if text.startswith("/"):
        raise ValueError(
            "is absolute, but paths are compared relative to the workspace. "
            "Leave out the '/' at the start and give the folder in path"
        )
    parts = [part for part in text.split("/") if part not in {"", "."}]
    if ".." in parts:
        raise ValueError("contains '..'. Give the folder in path instead")
    if not parts:
        raise ValueError("names no file. Use '**' for every file")
    if not text.endswith("/"):
        return tuple(parts)
    return ("**", *parts, "**") if len(parts) == 1 else (*parts, "**")


def _expanded(pattern: str) -> list[str]:
    enclosing: list[tuple[list[str], list[str]]] = []
    finished: list[str] = []
    current = [""]
    for token in _TOKEN.finditer(pattern):
        brace: str | None = token["brace"]
        if brace is None or (brace == "," and not enclosing):
            text = brace or _literal(token)
            current = [f"{start}{text}" for start in current]
        elif brace == "{":
            enclosing.append((finished, current))
            finished, current = [], [""]
        elif brace == ",":
            finished, current = [*finished, *current], [""]
        else:
            if not enclosing:
                raise ValueError(r"has no '{' for a '}'. Write \} for the character itself")
            choices = [*finished, *current]
            finished, current = enclosing.pop()
            current = _combined(current, choices)
    if enclosing:
        raise ValueError(r"has no '}' for a '{'. Write \{ for the character itself")
    return current


def _literal(token: re.Match[str]) -> str:
    escaped: str | None = token["escaped"]
    if escaped is not None:
        if escaped.isalnum():
            raise ValueError("has a backslash before a letter or digit. Use '/' between folders")
        return f"[{escaped}]" if escaped in "*?[" else escaped
    allowed: str | None = token["set"]
    if allowed is not None:
        if not allowed:
            raise ValueError(r"has an empty '[]'. Write \[ for the character itself")
        if any(found[0][0] > found[0][2] for found in _CLASS_RANGE.finditer(allowed)):
            raise ValueError("has a range that runs backwards, such as [z-a]")
        negation: str = token["negation"]
        return f"[{'!' if negation else ''}{allowed}]"
    text: str = token["text"]
    if text == "\\":
        raise ValueError(r"ends with a backslash. Write \\ for the character itself")
    if text == "[":
        raise ValueError(r"has no ']' for a '['. Write \[ for the character itself")
    return text


def _combined(starts: list[str], choices: list[str]) -> list[str]:
    if len(choices) == 1 and _RANGE.fullmatch(choices[0]):
        raise ValueError("has a range in braces. List the values, such as {1,2,3}")
    if len(starts) * len(choices) > _MAX_ALTERNATIVES:
        raise ValueError(f"stands for more than {_MAX_ALTERNATIVES} patterns. Use fewer braces")
    return [f"{start}{choice}" for start in starts for choice in choices]


__all__ = ["PATTERN_SYNTAX", "match_glob", "path_patterns_param", "require_usable_pattern"]
