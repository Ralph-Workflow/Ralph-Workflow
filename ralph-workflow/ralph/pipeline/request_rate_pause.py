from __future__ import annotations

from typing import TYPE_CHECKING, Final

from ralph.agents.invoke._completion_termination import attempt_facts_for_failure
from ralph.agents.provider_limit_texts import REQUEST_RATE_LIMITED_SIGNAL
from ralph.recovery.failure_classifier import provider_reset_ms_for_failure
from ralph.recovery.unavailability_reason import (
    DEFAULT_UNAVAILABILITY_BACKOFF_POLICY,
    UnavailabilityReason,
)

if TYPE_CHECKING:
    from datetime import datetime

MAX_PAUSE_SECONDS: Final = 90.0


def stopped_by_the_request_rate(exc: BaseException) -> bool:
    signal = attempt_facts_for_failure(exc).typed_signal
    return signal is not None and signal.name == REQUEST_RATE_LIMITED_SIGNAL


def pause_before_resuming(exc: BaseException, *, now_utc: datetime) -> float | None:
    if not stopped_by_the_request_rate(exc):
        return None
    policy = DEFAULT_UNAVAILABILITY_BACKOFF_POLICY[UnavailabilityReason.REQUEST_RATE_LIMITED]
    stated_ms = provider_reset_ms_for_failure(exc, now_utc=now_utc) or 0
    pause = max(policy.base_backoff_ms, stated_ms) / 1000
    return pause if pause <= MAX_PAUSE_SECONDS else None


__all__ = ["MAX_PAUSE_SECONDS", "pause_before_resuming", "stopped_by_the_request_rate"]
