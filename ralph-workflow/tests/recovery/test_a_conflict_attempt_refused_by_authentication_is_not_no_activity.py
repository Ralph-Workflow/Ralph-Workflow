from __future__ import annotations

import pytest

from ralph.agents.invoke import BrokenAgentExitError
from ralph.recovery.conflict_attempt_outcome import ConflictAttemptOutcome
from ralph.recovery.failure_classifier import FailureClassifier
from ralph.recovery.unavailability_reason import UnavailabilityReason

_CURSOR_LOGGED_OUT = (
    "Error: Authentication required. Please run 'agent login' first, "
    "or set CURSOR_API_KEY environment variable.\n"
)


def _cursor_exit_before_any_output() -> BrokenAgentExitError:
    return BrokenAgentExitError(
        "agent",
        reason="no_output",
        elapsed_seconds=1.5,
        grace_seconds=10.0,
        returncode=1,
        stderr=_CURSOR_LOGGED_OUT,
    )


@pytest.mark.parametrize(
    "outcome", [ConflictAttemptOutcome.NO_ACTIVITY, ConflictAttemptOutcome.ATTEMPT_FAILED]
)
def test_a_logged_out_agent_is_an_authentication_outage_not_a_silent_agent(
    outcome: ConflictAttemptOutcome,
) -> None:
    failure = FailureClassifier().classify_outcome(
        outcome,
        phase="rebase_conflict_resolution",
        agent="cursor/auto",
        raw_failure=_cursor_exit_before_any_output(),
    )

    assert failure.unavailability_reason is UnavailabilityReason.AUTH_CONFIG
    assert not failure.counts_against_budget


def test_an_agent_that_left_conflicts_behind_keeps_its_outcome() -> None:
    failure = FailureClassifier().classify_outcome(
        ConflictAttemptOutcome.UNRESOLVED_REMAINING,
        phase="rebase_conflict_resolution",
        agent="cursor/auto",
        unresolved_count=2,
        raw_failure=_cursor_exit_before_any_output(),
    )

    assert failure.unavailability_reason is None
