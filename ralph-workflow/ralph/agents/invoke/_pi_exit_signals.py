from __future__ import annotations

import json
from typing import cast

_PI_CONTEXT_EXHAUSTED_STOP_REASON = "length"
_PI_PROVIDER_FAILURE_STOP_REASON = "error"
_PI_COMPLETED_STOP_REASONS = frozenset({"stop", "tooluse"})
_PI_PROVIDER_FAILURE_FALLBACK_REASON = "provider reported an unspecified failure"


def _as_str_object_dict(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    return {key: item for key, item in value.items() if isinstance(key, str)}


def _is_pi_agent(agent_name: str) -> bool:
    normalized = agent_name.casefold()
    return normalized == "pi" or normalized.startswith("pi/")


def _message_has_length_stop_reason(message: object) -> bool:
    if not isinstance(message, dict):
        return False
    stop_reason = message.get("stopReason")
    return isinstance(stop_reason, str) and (
        stop_reason.casefold() == _PI_CONTEXT_EXHAUSTED_STOP_REASON
    )


def _line_has_pi_context_exhaustion(line: str) -> bool:
    try:
        parsed = cast("object", json.loads(line))
    except json.JSONDecodeError:
        return False
    if not isinstance(parsed, dict):
        return False
    obj = cast("dict[str, object]", parsed)
    assistant_event = obj.get("assistantMessageEvent")
    if isinstance(assistant_event, dict):
        event_dict = cast("dict[str, object]", assistant_event)
        event_type = event_dict.get("type")
        stop_reason = event_dict.get("stopReason")
        return (
            event_type == "done"
            and isinstance(stop_reason, str)
            and stop_reason.casefold() == _PI_CONTEXT_EXHAUSTED_STOP_REASON
        )
    if _message_has_length_stop_reason(obj.get("message")):
        return True
    messages = obj.get("messages")
    if isinstance(messages, list):
        return any(_message_has_length_stop_reason(message) for message in messages)
    return False


def has_pi_context_exhaustion_signal(agent_name: str, output: list[str]) -> bool:
    if not _is_pi_agent(agent_name):
        return False
    return any(_line_has_pi_context_exhaustion(line) for line in output)


def _message_provider_failure_reason(message: object) -> str | None:
    if not isinstance(message, dict):
        return None
    message_dict = cast("dict[str, object]", message)
    stop_reason = message_dict.get("stopReason")
    if not isinstance(stop_reason, str):
        return None
    if stop_reason.casefold() != _PI_PROVIDER_FAILURE_STOP_REASON:
        return None
    error_message = message_dict.get("errorMessage")
    if isinstance(error_message, str) and error_message.strip():
        return error_message
    return _PI_PROVIDER_FAILURE_FALLBACK_REASON


def _exhausted_retry_ladder_reason(obj: dict[str, object]) -> str | None:
    if obj.get("type") != "auto_retry_end" or obj.get("success") is not False:
        return None
    final_error = obj.get("finalError")
    if isinstance(final_error, str) and final_error.strip():
        return final_error
    return _PI_PROVIDER_FAILURE_FALLBACK_REASON


def _turn_messages(obj: dict[str, object]) -> list[object]:
    messages = obj.get("messages")
    return [
        obj.get("message"),
        *(cast("list[object]", messages) if isinstance(messages, list) else ()),
    ]


def _turn_completed(message: object) -> bool:
    if not isinstance(message, dict):
        return False
    stop_reason = cast("dict[str, object]", message).get("stopReason")
    return isinstance(stop_reason, str) and stop_reason.casefold() in _PI_COMPLETED_STOP_REASONS


def _provider_failure_after_line(line: str, pending: str | None) -> str | None:
    try:
        parsed = cast("object", json.loads(line))
    except json.JSONDecodeError:
        return pending
    if not isinstance(parsed, dict):
        return pending
    obj = cast("dict[str, object]", parsed)
    for message in _turn_messages(obj):
        if _turn_completed(message):
            pending = None
        else:
            pending = pending or _message_provider_failure_reason(message)
    return pending or _exhausted_retry_ladder_reason(obj)


def pi_provider_failure_reason(agent_name: str, output: list[str]) -> str | None:
    if not _is_pi_agent(agent_name):
        return None
    failure: str | None = None
    for line in output:
        failure = _provider_failure_after_line(line, failure)
    return failure


def _line_is_pi_settle(line: str) -> bool:
    try:
        parsed = cast("object", json.loads(line))
    except json.JSONDecodeError:
        return False
    return isinstance(parsed, dict) and cast("dict[str, object]", parsed).get("type") == (
        "agent_settled"
    )


def pi_settled_on_its_own(agent_name: str, output: list[str]) -> bool:
    return _is_pi_agent(agent_name) and any(_line_is_pi_settle(line) for line in output)


__all__ = [
    "has_pi_context_exhaustion_signal",
    "pi_provider_failure_reason",
    "pi_settled_on_its_own",
]
