from __future__ import annotations

from ralph.agents.invoke._quota_exhausted_error import QuotaExhaustedError


class ProviderOverloadedError(QuotaExhaustedError):
    __slots__ = ()
    summary = "the provider is overloaded"


__all__ = ["ProviderOverloadedError"]
