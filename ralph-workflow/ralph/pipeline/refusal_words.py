from __future__ import annotations

import json
import re
from html import unescape
from typing import Final, cast

from ralph._typed_attrs import read_attr
from ralph.agents.invoke._direct_mcp_recovery import condense_failure_text
from ralph.display.line_sanitizer import strip_terminal_control
from ralph.git.secret_content import redact_secrets
from ralph.recovery.failure_classifier import (
    classify_failure,
    transport_frame_unavailability_reason,
)
from ralph.recovery.transport_failure_frames import last_transport_failure_message
from ralph.recovery.unavailability_reason import PROVIDER_UNAVAILABILITY_REASONS

_HIDDEN: Final = "***"
_READ_CHARACTERS: Final = 4_000
_WEB_PAGE: Final = re.compile(r"<(?:!doctype\s+html|html)\b.*", re.IGNORECASE | re.DOTALL)
_TITLE: Final = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_NO_TEXT: Final = re.compile(r"<(script|style)\b.*?</\1\s*>|<[^>]*>", re.IGNORECASE | re.DOTALL)
_JSON_ANSWER: Final = re.compile(
    r"\{.*?\"(?:message|detail|error_description)\"\s*:\s*\"(?P<text>(?:[^\"\\]|\\.)+).*", re.DOTALL
)
_URL_LOGIN: Final = re.compile(r"(?P<kept>\b[a-z][a-z0-9+.-]*://)[^\s/@\"'<>]+(?=@)", re.IGNORECASE)
_URL_QUERY: Final = re.compile(
    r"(?P<kept>\b[a-z][a-z0-9+.-]*://[^\s?#\"'<>]+[?#])[^\s\"'<>]+", re.IGNORECASE
)
_AUTHORIZATION: Final = re.compile(
    r"(?P<kept>\b(?:bearer|basic)\s+)(?=[^\s\"',;]*\d)[^\s\"',;]{8,}", re.IGNORECASE
)
_NAMED_SECRET: Final = re.compile(
    r"(?P<kept>(?:api[ _-]?key|token|secret|password|passwd|credential)s?[\"']?\s*[:=]\s*[\"']?)"
    r"(?!\d+\b)(?=[^\s\"',;]*\d)[^\s\"',;]{6,}",
    re.IGNORECASE,
)
_KEY: Final = re.compile(
    r"(?P<kept>)(?:"
    r"\b(?:sk|pk|rk|gsk|xai|pplx|key)[-_](?=[\w-]*\d)[\w-]{8,}"
    r"|\bAIza[\w-]{20,}"
    r"|\bya29\.[\w.-]+"
    r"|\beyJ[\w-]+(?:\.[\w-]+)+"
    r"|(?<![\w-])(?=\w*\d)(?=\w*[A-Za-z])\w{24,}"
    r")"
)
_SECRETS: Final = (_URL_LOGIN, _URL_QUERY, _AUTHORIZATION, _NAMED_SECRET, _KEY)


def readable_failure(text: str) -> str:
    hidden = redact_secrets(text[:_READ_CHARACTERS])
    for pattern in _SECRETS:
        hidden = pattern.sub(rf"\g<kept>{_HIDDEN}", hidden)
    return condense_failure_text(hidden)


def _given_reason(exc: BaseException) -> str:
    detail = read_attr(exc, "provider_quota_detail", None)
    own = detail if isinstance(detail, str) else read_attr(exc, "stderr", None)
    said = last_transport_failure_message(exc)
    texts = (own, said) if own is detail else (said, own)
    return next((text for text in texts if isinstance(text, str) and text.strip()), "")


def _text_of_a_page(page: re.Match[str]) -> str:
    title = _TITLE.search(page[0])
    return unescape(title[1] if title is not None else _NO_TEXT.sub(" ", page[0]))


def _message_of_an_answer(answer: re.Match[str]) -> str:
    try:
        message = cast("object", json.loads(f'"{answer["text"]}"', strict=False))
    except ValueError:
        return answer["text"]
    return str(message)


def _is_a_refusal(exc: BaseException) -> bool:
    found = {
        transport_frame_unavailability_reason(exc),
        classify_failure(exc, phase="", agent=None).unavailability_reason,
    }
    return not PROVIDER_UNAVAILABILITY_REASONS.isdisjoint(found)


def refusal_words(exc: BaseException) -> str:
    if not _is_a_refusal(exc):
        return ""
    text = _given_reason(exc)[:_READ_CHARACTERS]
    text = _JSON_ANSWER.sub(_message_of_an_answer, text, count=1)
    plain = strip_terminal_control(_WEB_PAGE.sub(_text_of_a_page, text))
    printable = "".join(character if character.isprintable() else " " for character in plain)
    words = readable_failure(printable)
    return f" Reason given: {words}" if words else ""


__all__ = ["readable_failure", "refusal_words"]
