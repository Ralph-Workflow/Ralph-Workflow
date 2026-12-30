from __future__ import annotations

from ralph.agents.invoke._agent_inactivity_timeout_error import AgentInactivityTimeoutError
from ralph.agents.invoke._broken_agent_exit_error import BrokenAgentExitError
from ralph.agents.invoke._completion_termination import attempt_facts_for_failure
from ralph.agents.invoke._open_code_resumable_exit_error import OpenCodeResumableExitError
from ralph.pipeline import retryable_failure
from ralph.pipeline.agent_retry_intent import (
    AgentRetryIntent,
    agent_retry_intent_for_failure,
    resume_agent_retry_intent,
)
from ralph.recovery.attempt_facts import TerminationIssuer
from ralph.recovery.attempt_outcome import AttemptOutcome
from ralph.recovery.attempt_outcome_kind import AttemptOutcomeKind
from ralph.recovery.failure_classifier import FailureClassifier, _is_subscription_limit_message
from ralph.recovery.failure_details import provider_message_parts


def resolve_retry_intent(
    failure: AttemptOutcome | Exception,
    *,
    phase: str,
    agent: str | None,
    session_id: str | None,
    inactivity_error_type: type[Exception],
    exc: Exception | None = None,
    resumed_session_id: str | None = None,
) -> AgentRetryIntent | None:
    if isinstance(failure, AttemptOutcome):
        return _intent_from_outcome(
            failure,
            exc=exc,
            phase=phase,
            agent=agent,
            session_id=session_id,
            resumed_session_id=resumed_session_id,
        )
    return _intent_from_exception(
        failure,
        phase=phase,
        agent=agent,
        session_id=session_id,
        inactivity_error_type=inactivity_error_type,
    )


def _intent_from_outcome(
    outcome: AttemptOutcome,
    *,
    exc: Exception | None,
    phase: str,
    agent: str | None,
    session_id: str | None,
    resumed_session_id: str | None,
) -> AgentRetryIntent | None:
    failure_reason = type(exc).__name__ if exc is not None else outcome.reason
    if outcome.kind is AttemptOutcomeKind.AGENT_DEAD:
        return AgentRetryIntent(
            failure_reason=failure_reason,
            skip_same_agent_retries=True,
            failed_agent_name=agent,
            broken_agent_reason=exc.reason if isinstance(exc, BrokenAgentExitError) else None,
            broken_agent_returncode=exc.returncode
            if isinstance(exc, BrokenAgentExitError)
            else None,
            broken_agent_stderr=exc.stderr if isinstance(exc, BrokenAgentExitError) else "",
            failure=exc,
        )
    ended_session_id = session_that_ended_cleanly(exc)
    if ended_session_id is not None and outcome.issuer in {
        None,
        TerminationIssuer.POST_EXIT_WATCHDOG,
    }:
        return (
            AgentRetryIntent(action="fresh", failure_reason=failure_reason)
            if ended_session_id == resumed_session_id
            else resume_agent_retry_intent(ended_session_id, failure_reason=failure_reason)
        )
    if outcome.kind is AttemptOutcomeKind.RUNTIME_ENDED:
        killed_session_id = _session_safe_to_resume(exc)
        return (
            resume_agent_retry_intent(killed_session_id, failure_reason=failure_reason)
            if killed_session_id is not None and killed_session_id != resumed_session_id
            else AgentRetryIntent(
                failure_reason=failure_reason,
                skip_same_agent_retries=True,
                failed_agent_name=agent,
            )
        )
    if not retryable_failure.retryable_from_outcome(outcome):
        return None
    reset_tool_registry = (
        FailureClassifier().classify(exc, phase=phase, agent=agent).reset_tool_registry
        if exc is not None
        else False
    )
    return agent_retry_intent_for_failure(
        failure_reason=failure_reason,
        session_id=session_id,
        reset_tool_registry=reset_tool_registry,
    )


def session_that_ended_cleanly(exc: Exception | None) -> str | None:
    if not isinstance(exc, OpenCodeResumableExitError) or exc.returncode != 0:
        return None
    return exc.resumable_session_id or None


def _session_safe_to_resume(exc: Exception | None) -> str | None:
    if not isinstance(exc, AgentInactivityTimeoutError) or exc.session_resume_safe is not True:
        return None
    return exc.resumable_session_id or None


def _intent_from_exception(
    exc: Exception,
    *,
    phase: str,
    agent: str | None,
    session_id: str | None,
    inactivity_error_type: type[Exception],
) -> AgentRetryIntent | None:
    if (
        attempt_facts_for_failure(exc).typed_signal is not None
        or type(exc).__name__
        in {
            "PiContextExhaustedExitError",
            "PiProviderFailureExitError",
        }
        or retryable_failure.quota_termination_observed(exc)
        or _is_subscription_limit_message(provider_message_parts(exc))
    ):
        return AgentRetryIntent(
            failure_reason=type(exc).__name__,
            skip_same_agent_retries=True,
            failed_agent_name=agent,
            broken_agent_reason=exc.reason if isinstance(exc, BrokenAgentExitError) else None,
            broken_agent_returncode=exc.returncode
            if isinstance(exc, BrokenAgentExitError)
            else None,
            broken_agent_stderr=exc.stderr if isinstance(exc, BrokenAgentExitError) else "",
            failure=exc,
        )
    if retryable_failure.retryable_agent_failure_reason(exc, inactivity_error_type) is None:
        return None
    classified = FailureClassifier().classify(exc, phase=phase, agent=agent)
    return agent_retry_intent_for_failure(
        failure_reason=type(exc).__name__,
        session_id=session_id,
        reset_tool_registry=classified.reset_tool_registry,
    )


__all__ = ("resolve_retry_intent", "session_that_ended_cleanly")
