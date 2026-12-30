from __future__ import annotations

from typing import ClassVar

from ralph.agents.invoke._agent_invocation_error import AgentInvocationError
from ralph.agents.provider_limit_texts import (
    REQUEST_RATE_LIMITED_SIGNAL,
    REQUEST_RATE_SUMMARY,
    only_the_request_rate_is_limited,
)
from ralph.recovery.attempt_facts import TerminationIssuer
from ralph.recovery.typed_signal import TypedSignal

_MAX_QUOTA_DETAIL_CHARS = 512


class QuotaExhaustedError(AgentInvocationError):
    __slots__ = ("provider_quota_detail", "skip_same_agent_retries")
    typed_signal_provider_originated: bool = True
    summary: ClassVar[str] = "quota or rate limit is exhausted"

    def __init__(
        self,
        agent_name: str,
        detail: str | None = None,
        *,
        returncode: int = 0,
        issuer: str = TerminationIssuer.QUOTA_DETECTOR.value,
        parsed_output: list[str] | None = None,
    ) -> None:
        self.skip_same_agent_retries = True
        excerpt = ""
        if detail:
            excerpt = "".join(
                character if character.isprintable() else " "
                for character in detail[:_MAX_QUOTA_DETAIL_CHARS]
            ).strip()
        self.provider_quota_detail = excerpt
        message = REQUEST_RATE_SUMMARY if self._is_request_rate_limit else self.summary
        if excerpt:
            message = f"{excerpt}; {message}"
        super().__init__(
            agent_name,
            returncode,
            message,
            parsed_output=parsed_output,
            issuer=issuer,
        )

    @property
    def _is_request_rate_limit(self) -> bool:
        return type(self) is QuotaExhaustedError and only_the_request_rate_is_limited(
            self.provider_quota_detail
        )

    @property
    def typed_signal(self) -> TypedSignal:
        return TypedSignal(
            name=(
                REQUEST_RATE_LIMITED_SIGNAL if self._is_request_rate_limit else type(self).__name__
            ),
            provider_originated=type(self).typed_signal_provider_originated,
        )


__all__ = ["QuotaExhaustedError"]
