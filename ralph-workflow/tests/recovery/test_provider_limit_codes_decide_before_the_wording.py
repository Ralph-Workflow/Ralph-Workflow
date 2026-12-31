from __future__ import annotations

import json

import pytest

from ralph.agents.invoke import QuotaExhaustedError
from ralph.agents.provider_limit_texts import only_the_request_rate_is_limited
from ralph.recovery.failure_classifier import (
    provider_text_unavailability_reason,
    typed_signal_unavailability_reason,
)
from ralph.recovery.unavailability_reason import UnavailabilityReason

_RATE = UnavailabilityReason.REQUEST_RATE_LIMITED
_USED_UP = UnavailabilityReason.OUT_OF_CREDITS

_PLAN_RATE = (
    "Token Plan rate limit reached: Upgrade your Token Plan or switch to pay-as-you-go API "
    "usage. (2062)"
)
_PLAN_USED_UP = "The Token Plan usage limit has been reached. (2067)"


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (_PLAN_RATE, _RATE),
        ("M Plan rate limit reached. (2062)", _RATE),
        ("rate limit exceeded(TPM) (1039)", _RATE),
        ("usage limit exceeded (2056)", _USED_UP),
        (_PLAN_USED_UP, _USED_UP),
        ("rate limit exceeded(TPM) (2067)", _USED_UP),
        (f"{_PLAN_RATE} {_PLAN_USED_UP}", _USED_UP),
        ("Token Plan rate limit reached: Upgrade your Token Plan.", _RATE),
    ],
)
def test_the_code_decides_and_the_wording_only_without_one(
    text: str, reason: UnavailabilityReason
) -> None:
    refusal = QuotaExhaustedError("opencode", f"AI_APICallError: {text}")
    frame = json.dumps({"type": "error", "error": {"data": {"message": text}}})

    assert typed_signal_unavailability_reason(refusal.typed_signal) is reason
    assert provider_text_unavailability_reason([text]) is reason
    assert only_the_request_rate_is_limited(frame) is (reason is _RATE)
