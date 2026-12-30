from __future__ import annotations

from typing import TYPE_CHECKING

from ralph.agents._agy_upstream_diagnostic import (
    agy_fresh_cli_log_tail,
    agy_quota_refusal_message,
)
from ralph.agents.invoke._pi_retry_ladder import without_recovered_refusals
from ralph.agents.invoke._quota_exhausted_error import QuotaExhaustedError
from ralph.agents.parsers.content_channel import (
    _NON_PROVIDER_EVENT_KINDS,
    ContentChannel,
    ProviderText,
    _event_kind,
    _is_explicit_provider_failure_output,
    _is_provider_error_event,
    _is_provider_failure_output,
    _parse_json_event,
    channel_of,
    provider_evidence_text,
    provider_text,
)
from ralph.recovery.failure_classifier import (
    _SUBSCRIPTION_LIMIT_SUBSTRINGS,
    _is_subscription_limit_message,
)

if TYPE_CHECKING:
    from pathlib import Path


def provider_quota_line_matches(text: ProviderText) -> bool:
    line = text.text
    normalized = line.strip().casefold()
    return (
        _is_explicit_provider_failure_output(line)
        or any(normalized == marker.casefold() for marker in _SUBSCRIPTION_LIMIT_SUBSTRINGS)
    ) and _is_subscription_limit_message([line])


def provider_quota_kill_evidence(text: ProviderText) -> bool:
    event = _parse_json_event(text.text)
    return event is None or _is_provider_error_event(event)


def provider_quota_stderr_line_matches(text: ProviderText) -> bool:
    return _is_subscription_limit_message([text.text])


def provider_quota_log_detail_matches(detail: str) -> bool:
    return any(
        _is_subscription_limit_message([line])
        for line in detail.splitlines()
        if line.strip() and channel_of(line) is ContentChannel.PROVIDER
    )


def provider_quota_output_line_matches(text: ProviderText, *, include_output: bool) -> bool:
    line = text.text
    return (
        _is_provider_failure_output(line)
        and (include_output or _is_explicit_provider_failure_output(line))
        and _is_subscription_limit_message([line])
    )


def is_quota_kill_evidence(detail: str) -> bool:
    text = provider_evidence_text(detail)
    return text is not None and provider_quota_kill_evidence(text)


def provider_quota_line_evidence(
    line: str, *, channel: ContentChannel | None = None
) -> ProviderText | None:
    if channel is not None and channel is not ContentChannel.PROVIDER:
        return None
    event = _parse_json_event(line)
    if event:
        if _event_kind(event) in _NON_PROVIDER_EVENT_KINDS or not _is_provider_error_event(event):
            return None
        parsed_text = ProviderText(text=line)
        return parsed_text if provider_quota_line_matches(parsed_text) else None
    text = provider_text(line)
    return text if text is not None and provider_quota_line_matches(text) else None


def agy_log_quota_refusal(agy_cli_log: tuple[Path, int] | None) -> str | None:
    if agy_cli_log is None:
        return None
    tail = agy_fresh_cli_log_tail(*agy_cli_log)
    if not (provider_quota_log_detail_matches(tail) and is_quota_kill_evidence(tail)):
        return None
    return agy_quota_refusal_message(tail)


def is_provider_quota_output_line(line: str) -> bool:
    return provider_quota_line_evidence(line) is not None


def raise_if_quota_exhausted(
    agent_name: str,
    stderr_text: str,
    parsed_output: list[str] | None,
    *,
    include_output: bool,
) -> None:
    output = parsed_output or []
    for line in stderr_text.splitlines() or [stderr_text]:
        text = provider_evidence_text(line)
        if text is not None and provider_quota_stderr_line_matches(text):
            raise QuotaExhaustedError(agent_name, line, parsed_output=output or [line])
    for source in without_recovered_refusals(agent_name, output):
        for line in source.splitlines() or [source]:
            text = provider_text(line)
            if text is not None and provider_quota_output_line_matches(
                text, include_output=include_output
            ):
                raise QuotaExhaustedError(agent_name, line, parsed_output=output)


__all__ = [
    "agy_log_quota_refusal",
    "is_provider_quota_output_line",
    "is_quota_kill_evidence",
    "provider_quota_kill_evidence",
    "provider_quota_line_evidence",
    "provider_quota_line_matches",
    "provider_quota_log_detail_matches",
    "provider_quota_output_line_matches",
    "provider_quota_stderr_line_matches",
    "raise_if_quota_exhausted",
]
