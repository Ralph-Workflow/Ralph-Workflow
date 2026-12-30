from __future__ import annotations

import re
from typing import Final

_NO_REASON: Final[str] = "failed, no reason given"
_REASON_KEYS: Final[tuple[str, ...]] = ("message", "errorMessage", "reason", "text")
_NESTED_KEYS: Final[tuple[str, ...]] = ("error", "content", "data")
_LABEL_KEYS: Final[tuple[str, ...]] = ("type", "name")
_WRAPPER: Final[re.Pattern[str]] = re.compile(
    r"\s*(?:tool call error:|tool call failed for `[^`]*`|caused by:|mcp error:?\s*-326\d\d:"
    r"|<tool_use_error>|tool '(?P<tool>[^']*)' failed:)\s*",
    re.IGNORECASE,
)


def failed_call_reason(*sources: object, shown_tool: str = "") -> str:
    for source in sources:
        text = _text_of(source).strip()
        if text:
            return _innermost(text, shown_tool)
    return _NO_REASON


def _text_of(source: object) -> str:
    if isinstance(source, str):
        return source
    if isinstance(source, list):
        blocks = (block.get("text") if isinstance(block, dict) else block for block in source)
        return "\n".join(text for text in blocks if isinstance(text, str) and text.strip())
    if not isinstance(source, dict):
        return ""
    texts = (
        *(source.get(key) for key in _REASON_KEYS),
        *(_text_of(source.get(key)) for key in _NESTED_KEYS),
        *(source.get(key) for key in _LABEL_KEYS),
    )
    return next((text for text in texts if isinstance(text, str) and text.strip()), "")


def _innermost(text: str, shown_tool: str) -> str:
    reason = text.removesuffix("</tool_use_error>")
    tool = shown_tool
    while (wrapper := _WRAPPER.match(reason)) is not None:
        reason = reason[wrapper.end() :]
        tool = wrapper["tool"] or tool
    if not reason.strip():
        return text
    return reason if tool == shown_tool else f"{tool}: {reason}"


__all__ = ["failed_call_reason"]
