from __future__ import annotations

import functools
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ralph.agents.timeout_clock import FakeClock
from ralph.phases.commit_review import CommitReviewRejected
from ralph.pipeline import checkpoint
from ralph.pipeline.agent_chain_state import AgentChainState
from ralph.pipeline.reducer import reduce
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import load_policy
from ralph.recovery.agent_failure_ledger import Cooldown
from ralph.recovery.controller import RecoveryController, RecoveryControllerOptions
from ralph.recovery.restored_cooldowns import restored_cooldowns

if TYPE_CHECKING:
    from ralph.policy.models import PipelinePolicy

_DEFAULTS_DIR = Path(__file__).resolve().parents[2] / "ralph" / "policy" / "defaults"
_DEVELOPMENT = "development"
_REVIEW = "development_commit_review"
_AUTHOR = "pi/glm"
_OTHER = "claude"
_REASON = "tool.py:12 adds a lint suppression"
_REF = "refs/ralph/proposals/run/1"

_ENGINE_REFUSAL = CommitReviewRejected(reason=_REASON, ref=_REF, hard=True, fixable_in_place=True)
_REVIEWER_REFUSAL = CommitReviewRejected(reason=_REASON, ref=_REF)
_REFUSAL_BEFORE_THE_REVIEW = CommitReviewRejected(reason=_REASON, ref=_REF, hard=True)


@functools.cache
def _policy() -> PipelinePolicy:
    return load_policy(_DEFAULTS_DIR).pipeline


def _controller(clock: FakeClock, cooldowns: dict[str, object] | None = None) -> RecoveryController:
    restored = restored_cooldowns(cooldowns, clock=clock)
    return RecoveryController(
        options=RecoveryControllerOptions(
            cycle_cap=10,
            clock=clock,
            backoff_attempts=restored.backoff_attempts,
            unavailability_entries=restored.entries,
        )
    )


def _in_review(
    state: PipelineState | None = None, *, chain: tuple[str, ...] = (_AUTHOR, _OTHER)
) -> PipelineState:
    before = state or PipelineState(
        phase=_REVIEW,
        phase_chains={
            _DEVELOPMENT: AgentChainState(agents=list(chain)),
            _REVIEW: AgentChainState(agents=list(chain)),
        },
    )
    return before.copy_with(
        phase=_REVIEW,
        previous_phase=_DEVELOPMENT,
        proposal_author=_AUTHOR,
        rollback_pending=False,
        rollback_ref=None,
    )


def _refuse(
    state: PipelineState, event: CommitReviewRejected, controller: RecoveryController
) -> PipelineState:
    refused, _effects = reduce(state, event, _policy(), recovery=controller)
    assert refused.phase == _DEVELOPMENT
    assert refused.last_review_rejection_reason == _REASON
    return refused


def _next_developer(
    controller: RecoveryController, chain: tuple[str, ...] = (_AUTHOR, _OTHER)
) -> str | None:
    return controller.preferred_agent_index(_DEVELOPMENT, list(chain), current_index=0).agent


def _assert_rests_for_a_minute(controller: RecoveryController, clock: FakeClock) -> None:
    status = controller.agent_eligibility(_DEVELOPMENT, _AUTHOR)
    assert isinstance(status, Cooldown)
    assert status.reason == "proposal_refused"
    assert status.until_ms - int(clock.monotonic() * 1000) == 60_000


def test_the_first_engine_refusal_goes_back_to_its_author() -> None:
    controller = _controller(FakeClock(start=0.0))

    _refuse(_in_review(), _ENGINE_REFUSAL, controller)

    assert _next_developer(controller) == _AUTHOR


def test_the_second_engine_refusal_in_a_row_gives_another_agent_a_turn() -> None:
    clock = FakeClock(start=0.0)
    controller = _controller(clock)

    once = _refuse(_in_review(), _ENGINE_REFUSAL, controller)
    _refuse(_in_review(once), _ENGINE_REFUSAL, controller)

    _assert_rests_for_a_minute(controller, clock)
    assert _next_developer(controller) == _OTHER
    clock.advance(60.0)
    assert _next_developer(controller) == _AUTHOR


@pytest.mark.parametrize("refusal", [_REVIEWER_REFUSAL, _REFUSAL_BEFORE_THE_REVIEW])
def test_any_other_refusal_rests_the_author_at_once(refusal: CommitReviewRejected) -> None:
    clock = FakeClock(start=0.0)
    controller = _controller(clock)

    _refuse(_in_review(), refusal, controller)

    _assert_rests_for_a_minute(controller, clock)
    assert _next_developer(controller) == _OTHER


def test_an_engine_refusal_after_a_reviewer_refusal_is_the_first_of_its_kind() -> None:
    clock = FakeClock(start=0.0)
    controller = _controller(clock)

    refused = _refuse(_in_review(), _REVIEWER_REFUSAL, controller)
    clock.advance(60.0)
    _refuse(_in_review(refused), _ENGINE_REFUSAL, controller)

    assert _next_developer(controller) == _AUTHOR


def test_an_author_who_also_reviews_can_do_both_after_the_first_engine_refusal() -> None:
    controller = _controller(FakeClock(start=0.0))
    alone = (_AUTHOR,)

    once = _refuse(_in_review(chain=alone), _ENGINE_REFUSAL, controller)

    assert controller.agents_now_available(_DEVELOPMENT, [_AUTHOR]) == [_AUTHOR]
    assert controller.agents_now_available(_REVIEW, [_AUTHOR]) == [_AUTHOR]

    _refuse(_in_review(once), _ENGINE_REFUSAL, controller)

    assert controller.agents_now_available(_REVIEW, [_AUTHOR]) == []


def test_the_only_agent_waits_for_its_own_cooldown_after_the_second_engine_refusal() -> None:
    clock = FakeClock(start=0.0)
    controller = _controller(clock)
    alone = (_AUTHOR,)

    once = _refuse(_in_review(chain=alone), _ENGINE_REFUSAL, controller)
    assert controller.earliest_available_wait_ms(_DEVELOPMENT, [_AUTHOR]) == 0

    _refuse(_in_review(once), _ENGINE_REFUSAL, controller)
    assert controller.earliest_available_wait_ms(_DEVELOPMENT, [_AUTHOR]) == 60_000

    clock.advance(60.0)
    assert _next_developer(controller, alone) == _AUTHOR


def test_a_resumed_run_still_knows_the_first_engine_refusal(tmp_path: Path) -> None:
    clock = FakeClock(start=0.0)
    saved_run = tmp_path / "checkpoint.json"

    checkpoint.save(_refuse(_in_review(), _ENGINE_REFUSAL, _controller(clock)), saved_run)
    resumed = checkpoint.load(saved_run)
    assert resumed is not None
    controller = _controller(clock, resumed.agent_cooldowns)
    assert _next_developer(controller) == _AUTHOR

    checkpoint.save(_refuse(_in_review(resumed), _ENGINE_REFUSAL, controller), saved_run)
    resumed_again = checkpoint.load(saved_run)
    assert resumed_again is not None
    controller = _controller(clock, resumed_again.agent_cooldowns)

    _assert_rests_for_a_minute(controller, clock)
    assert _next_developer(controller) == _OTHER
