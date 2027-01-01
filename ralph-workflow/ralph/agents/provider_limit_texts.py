from __future__ import annotations

from typing import Final

REQUEST_RATE_LIMITED_SIGNAL: Final = "ProviderRequestRateLimited"
PI_ASKS_AGAIN_IN_MS_FIELD: Final = "ralphAsksAgainInMs"
REQUEST_RATE_SUMMARY: Final = "the provider limits the request rate for now"

REQUEST_RATE_MARKERS: Final[tuple[str, ...]] = (
    "rate limit reached for requests",
    "rate limit exceeded(tpm)",
    "request frequency has been limited",
    "are cooling down (last error",
    "number of request tokens has exceeded your per-minute rate limit",
    "number of output tokens has exceeded your per-minute rate limit",
    "per-minute limit exceeded",
    "token plan rate limit reached",
)

UNSPECIFIC_LIMIT_MARKERS: Final[tuple[str, ...]] = (
    "rate_limit_error",
    "rate limit reached",
    "rate limit exceeded",
    "too many requests",
    "http 429",
    "status 429",
    "rejected (429)",
    "error (429)",
    "limited (429)",
)

USED_UP_MARKERS: Final[tuple[str, ...]] = (
    "You've hit your session limit",
    "You've hit your weekly limit",
    "You've hit your Opus limit",
    "Credit balance is too low",
    "You're out of extra usage",
    "Extra usage is required for long context requests",
    "reached your specified workspace API usage limits",
    "billing_error",
    "you exceeded your current quota",
    "insufficient_quota",
    "insufficient quota",
    "billing hard limit reached",
    "monthly spend limit reached",
    "selected model is at capacity",
    "you've run out of credits",
    "ve hit your usage limit",
    "set a spend limit to continue",
    "out of credits",
    "spend limit reached",
    "resource_exhausted",
    "resource exhausted",
    "quota exceeded",
    "quota exhausted",
    "individual quota reached",
    "quota limit has been exceeded",
    "credits exhausted",
    "no credits remaining",
    "insufficient credits",
    "insufficient balance",
    "usage limit exceeded",
    "usage limit reached for",
    "you've reached your weekly",
    "reached configured quota threshold",
    "third-party usage limit reached",
    "third-party quota reached",
    "request limit exceeded",
    "token limit exceeded",
    "plan limit reached",
    "billing threshold reached",
    "free tier limit exceeded",
    "daily limit reached",
    "hourly limit reached",
    "daily limit exceeded",
    "weekly/monthly limit exhausted",
    "weekly limit exceeded",
    "monthly limit exceeded",
    "usage limit has been reached",
    "token plan usage limit has been reached",
)


REQUEST_RATE_CODES: Final[tuple[str, ...]] = ("(1002)", "(1039)", "(2062)")
USED_UP_CODES: Final[tuple[str, ...]] = ("(2056)", "(2067)")


def only_the_request_rate_is_limited(text: str) -> bool:
    if any(code in text for code in USED_UP_CODES):
        return False
    if any(code in text for code in REQUEST_RATE_CODES):
        return True
    folded = text.casefold()
    return any(marker in folded for marker in REQUEST_RATE_MARKERS) and not any(
        marker.casefold() in folded for marker in USED_UP_MARKERS
    )


__all__ = [
    "PI_ASKS_AGAIN_IN_MS_FIELD",
    "REQUEST_RATE_CODES",
    "REQUEST_RATE_LIMITED_SIGNAL",
    "REQUEST_RATE_MARKERS",
    "REQUEST_RATE_SUMMARY",
    "UNSPECIFIC_LIMIT_MARKERS",
    "USED_UP_CODES",
    "USED_UP_MARKERS",
    "only_the_request_rate_is_limited",
]
