from __future__ import annotations

import json
from importlib import import_module
from typing import TYPE_CHECKING, Protocol, TypeGuard, cast

from ralph._typed_attrs import attr_or_none, is_callable_obj

from .content_channel import ContentChannel, channel_of

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from .agent_output_line import AgentOutputLine


class _LineClassifier(Protocol):
    def __call__(self, raw_line: str, /) -> Iterable[AgentOutputLine]: ...


def _is_line_classifier(value: object) -> TypeGuard[_LineClassifier]:
    return is_callable_obj(value)


def _parser_tagged_channel(parser_key: str, raw_line: str) -> ContentChannel | None:
    parsers_pkg = import_module("ralph.agents.parsers")
    get_parser = cast("Callable[[str], object] | None", getattr(parsers_pkg, "get_parser", None))
    if get_parser is None:
        return None
    try:
        parser = get_parser(parser_key)
    except ValueError:
        return None
    classify_line = attr_or_none(parser, "classify_line")
    if not _is_line_classifier(classify_line):
        return None
    for output_line in classify_line(raw_line):
        return output_line.channel
    return None


def line_channel(parser_key: str | None, raw_line: str) -> ContentChannel:
    if parser_key is not None:
        tagged = _parser_tagged_channel(parser_key, raw_line)
        if tagged is not None:
            return tagged
    return channel_of(raw_line)


def names_a_parent_tool_use(raw_line: str) -> bool:
    if '"parent_tool_use_id"' not in raw_line:
        return False
    try:
        event: object = json.loads(raw_line)
    except ValueError:
        return False
    return isinstance(event, dict) and bool(event.get("parent_tool_use_id"))


__all__ = ["line_channel", "names_a_parent_tool_use"]
