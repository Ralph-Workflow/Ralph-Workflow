from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Final, assert_never, cast

from ._absolute_reset_timestamp import AbsoluteResetTimestamp
from ._relative_reset_delay import RelativeResetDelay

_MS_PER_SECOND: Final = 1_000
_SECONDS_PER_UNIT: Final = (86_400, 3_600, 60, 1)

_STRICT_NUMERIC_VALUE: Final = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*$")
_PLAIN_RETRY_AFTER_HEADER: Final = re.compile(
    r"""(?<![A-Za-z0-9_])["']?retry[_-]after["']?\s*[:=]\s*(?:"([^"]*)"|'([^']*)'|([^\r\n;})]+))""",
    re.I,
)
_PLAIN_RESET_SECONDS: Final = re.compile(
    r"""(?<![A-Za-z0-9_])["']?(?:reset[_-]seconds|retry[_-]after[_-]seconds)["']?\s*[:=]\s*["']?(\d+(?:\.\d+)?)["']?(?![A-Za-z0-9_:-])""",
    re.I,
)
_PLAIN_RETRY_AFTER_MS: Final = re.compile(
    r"""(?<![A-Za-z0-9_])["']?(?:retry[_-]after[_-]ms|reset[_-]ms)["']?\s*[:=]\s*["']?(\d+(?:\.\d+)?)["']?(?![A-Za-z0-9_:-])""",
    re.I,
)
_RESET_AFTER_PHRASE: Final = re.compile(
    r"reset(?:s)?\s+(?:after|in)\s+(?:(\d+)\s*d\s*)?(?:(\d+)\s*h\s*)?(?:(\d+)\s*m\s*)?(?:(\d+)\s*s)?",
    re.I,
)
_RESET_AND_REQUEST_ON_ONE_CLOCK: Final = re.compile(
    r"will reset at (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]\[(\d{14})", re.I
)

_MILLISECOND_KEYS: Final[frozenset[str]] = frozenset(
    {"retry_after_ms", "retryafterms", "reset_ms", "resetms"}
)
_SECOND_KEYS: Final[frozenset[str]] = frozenset(
    {"reset_seconds", "resetseconds", "retry_after_seconds", "retryafterseconds"}
)
_RETRY_AFTER_KEYS: Final[frozenset[str]] = frozenset({"retry_after", "retryafter"})
_ABSOLUTE_TIMESTAMP_KEYS: Final[frozenset[str]] = frozenset(
    {"reset_at", "resetat", "retry_at", "retryat"}
)


type ProviderResetHint = RelativeResetDelay | AbsoluteResetTimestamp


def _normalize_key(key: str) -> str:
    return key.casefold().replace("-", "_")


def _positive_number(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value) if value > 0 else None
    if isinstance(value, str):
        match = _STRICT_NUMERIC_VALUE.fullmatch(value)
        if match is not None:
            parsed = float(match.group(1))
            return parsed if parsed > 0 else None
    return None


def _parse_iso_utc(raw: str) -> datetime | None:
    candidate = raw.strip()
    if "T" not in candidate and "t" not in candidate and " " not in candidate:
        return None
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _parse_http_date_utc(raw: str) -> datetime | None:
    candidate = raw.strip()
    if not candidate:
        return None
    try:
        parsed = parsedate_to_datetime(candidate)
    except (TypeError, ValueError, IndexError):
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _parse_timestamp_value(value: object) -> AbsoluteResetTimestamp | None:
    if not isinstance(value, str):
        return None
    parsed = _parse_iso_utc(value) or _parse_http_date_utc(value)
    if parsed is None:
        return None
    return AbsoluteResetTimestamp(reset_at_utc=parsed)


def _parse_retry_after_value(value: object) -> ProviderResetHint | None:
    numeric = _positive_number(value)
    if numeric is not None:
        return RelativeResetDelay(duration_ms=int(numeric * _MS_PER_SECOND))
    return _parse_timestamp_value(value)


_JSON_DECODER: Final = json.JSONDecoder(strict=False)


def _extract_json_objects(text: str) -> list[dict[str, object]]:
    objects: list[dict[str, object]] = []
    pos = 0
    length = len(text)
    while pos < length:
        brace = text.find("{", pos)
        if brace < 0:
            break
        try:
            decoded, end = cast("tuple[object, int]", _JSON_DECODER.raw_decode(text, brace))
        except json.JSONDecodeError:
            pos = brace + 1
            continue
        if isinstance(decoded, dict):
            objects.append(cast("dict[str, object]", decoded))
        pos = end
    return objects


def _iter_nested_mappings(root: dict[str, object]) -> list[dict[str, object]]:
    stack: list[dict[str, object]] = [root]
    result: list[dict[str, object]] = []
    while stack:
        current = stack.pop()
        result.append(current)
        stack.extend(
            cast("dict[str, object]", value)
            for value in current.values()
            if isinstance(value, dict)
        )
    return result


def _hints_from_mapping(
    mapping: dict[str, object],
) -> tuple[RelativeResetDelay | None, AbsoluteResetTimestamp | None]:
    relative: RelativeResetDelay | None = None
    absolute: AbsoluteResetTimestamp | None = None
    for key, value in mapping.items():
        norm = _normalize_key(key)
        if norm in _MILLISECOND_KEYS:
            ms = _positive_number(value)
            if ms is not None and relative is None:
                relative = RelativeResetDelay(duration_ms=int(ms))
        elif norm in _SECOND_KEYS:
            seconds = _positive_number(value)
            if seconds is not None and relative is None:
                relative = RelativeResetDelay(duration_ms=int(seconds * _MS_PER_SECOND))
        elif norm in _RETRY_AFTER_KEYS:
            parsed = _parse_retry_after_value(value)
            if isinstance(parsed, RelativeResetDelay) and relative is None:
                relative = parsed
            elif isinstance(parsed, AbsoluteResetTimestamp) and absolute is None:
                absolute = parsed
        elif norm in _ABSOLUTE_TIMESTAMP_KEYS and absolute is None:
            absolute = _parse_timestamp_value(value)
    return relative, absolute


def _hint_from_json_payloads(failure_text: str) -> ProviderResetHint | None:
    first_absolute: AbsoluteResetTimestamp | None = None
    for obj in _extract_json_objects(failure_text):
        for mapping in _iter_nested_mappings(obj):
            relative, absolute = _hints_from_mapping(mapping)
            if relative is not None:
                return relative
            if first_absolute is None and absolute is not None:
                first_absolute = absolute
    return first_absolute


def _delay_between_request_and_reset(failure_text: str) -> RelativeResetDelay | None:
    match = _RESET_AND_REQUEST_ON_ONE_CLOCK.search(failure_text)
    if match is None:
        return None
    reset_at, requested_at = str(match[1]), str(match[2])
    try:
        remaining = datetime.fromisoformat(reset_at) - datetime.fromisoformat(
            f"{requested_at[:8]}T{requested_at[8:]}"
        )
    except ValueError:
        return None
    ms = int(remaining.total_seconds() * _MS_PER_SECOND)
    return RelativeResetDelay(duration_ms=ms) if ms > 0 else None


def _hint_from_plain_text(failure_text: str) -> ProviderResetHint | None:
    ms_match = _PLAIN_RETRY_AFTER_MS.search(failure_text)
    if ms_match is not None:
        ms = int(float(ms_match.group(1)))
        if ms > 0:
            return RelativeResetDelay(duration_ms=ms)
    sec_match = _PLAIN_RESET_SECONDS.search(failure_text)
    if sec_match is not None:
        ms = int(float(sec_match.group(1)) * _MS_PER_SECOND)
        if ms > 0:
            return RelativeResetDelay(duration_ms=ms)
    header_match = _PLAIN_RETRY_AFTER_HEADER.search(failure_text)
    if header_match is not None:
        double_quoted, single_quoted, raw_unquoted = cast(
            "tuple[str | None, str | None, str | None]",
            header_match.groups(),
        )
        quoted = double_quoted if double_quoted is not None else single_quoted
        if quoted is not None:
            hint = _parse_retry_after_value(quoted)
        else:
            unquoted = (raw_unquoted or "").strip()
            hint = _parse_retry_after_value(unquoted)
            if hint is None and unquoted:
                hint = _parse_retry_after_value(unquoted.split(maxsplit=1)[0])
        if hint is not None:
            return hint
    measured = _delay_between_request_and_reset(failure_text)
    if measured is not None:
        return measured
    phrase = _RESET_AFTER_PHRASE.search(failure_text)
    if phrase is None:
        return None
    seconds = sum(
        int(amount) * unit
        for amount, unit in zip(phrase.groups(), _SECONDS_PER_UNIT, strict=True)
        if amount is not None
    )
    return RelativeResetDelay(duration_ms=seconds * _MS_PER_SECOND) if seconds > 0 else None


def parse_provider_reset_hint(failure_text: str) -> ProviderResetHint | None:
    return _hint_from_json_payloads(failure_text) or _hint_from_plain_text(failure_text)


def provider_stated_reset_ms(failure_text: str, *, now_utc: datetime) -> int | None:
    hint = parse_provider_reset_hint(failure_text)
    if hint is None:
        return None
    match hint:
        case RelativeResetDelay(duration_ms=duration_ms):
            return duration_ms if duration_ms > 0 else None
        case AbsoluteResetTimestamp(reset_at_utc=reset_at_utc):
            effective_now = (
                now_utc.replace(tzinfo=UTC) if now_utc.tzinfo is None else now_utc.astimezone(UTC)
            )
            delta_ms = int((reset_at_utc - effective_now).total_seconds() * _MS_PER_SECOND)
            return delta_ms if delta_ms > 0 else None
        case _ as unreachable:
            assert_never(unreachable)


__all__ = [
    "AbsoluteResetTimestamp",
    "ProviderResetHint",
    "RelativeResetDelay",
    "parse_provider_reset_hint",
    "provider_stated_reset_ms",
]
