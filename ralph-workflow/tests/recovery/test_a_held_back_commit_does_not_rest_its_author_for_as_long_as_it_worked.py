from __future__ import annotations

import pytest

from ralph.agents.timeout_clock import FakeClock
from ralph.recovery.attempt_facts import AttemptFacts
from ralph.recovery.controller import RecoveryController, RecoveryControllerOptions

_AUTHOR = "pi/glm"
_HALF_HOUR_MS = 30 * 60 * 1000


@pytest.mark.parametrize("workspace_changed", [True, None])
def test_the_author_of_a_held_back_commit_rests_briefly(workspace_changed: bool | None) -> None:
    controller = RecoveryController(options=RecoveryControllerOptions(clock=FakeClock(start=0.0)))
    controller.finalize_attempt(
        "development",
        _AUTHOR,
        facts=AttemptFacts(workspace_changed=workspace_changed),
        attempt_failed=False,
        attempt_duration_ms=_HALF_HOUR_MS,
    )

    assert controller.record_rejected_proposal("development", _AUTHOR) == 60_000
    assert not controller.agent_eligibility("development", _AUTHOR).is_eligible


def test_a_pool_resting_only_for_refused_work_counts_as_making_no_progress() -> None:
    controller = RecoveryController(options=RecoveryControllerOptions(clock=FakeClock(start=0.0)))
    agents = [_AUTHOR, "opencode/zai"]

    controller.record_rejected_proposal("development", agents[0])
    assert not controller.every_agent_cooling_for_no_progress("development", agents)

    controller.record_rejected_proposal("development", agents[1])
    assert controller.every_agent_cooling_for_no_progress("development", agents)
