from __future__ import annotations

from ralph.agents.idle_watchdog import WatchdogFireReason
from ralph.agents.invoke import AgentInactivityTimeoutError, InactivityTimeoutOpts
from ralph.pipeline.agent_retry_intent import resume_agent_retry_intent
from ralph.pipeline.state import AgentChainState, PipelineState
from ralph.recovery.controller import FailureContext, RecoveryController, RecoveryControllerOptions

_AGENT = "pi/minimax/MiniMax-M3"
_SESSION = "01a2c4d5-5a61-7217-9b06-d7ebc3b6a587"


def _state() -> PipelineState:
    return PipelineState(
        phase="development",
        phase_chains={"development": AgentChainState(agents=[_AGENT, "codex"], current_index=0)},
    )


def _silence(*, resume_safe: bool = True) -> AgentInactivityTimeoutError:
    return AgentInactivityTimeoutError(
        _AGENT,
        300.0,
        opts=InactivityTimeoutOpts(
            reason=WatchdogFireReason.NO_OUTPUT_DEADLINE,
            session_resume_safe=resume_safe,
            resumable_session_id=_SESSION,
        ),
    )


def _recover(state: PipelineState, error: AgentInactivityTimeoutError) -> PipelineState:
    controller = RecoveryController(options=RecoveryControllerOptions(cycle_cap=5))
    recovered, _effects, _event = controller.handle(
        state, error, FailureContext(phase="development", agent=_AGENT)
    )
    return recovered


def test_a_silent_agent_is_retried_in_the_session_it_was_killed_in() -> None:
    recovered = _recover(_state(), _silence())

    assert recovered.current_agent() == _AGENT
    assert recovered.agent_retry_intent.action == "resume"
    assert recovered.agent_retry_intent.session_id == _SESSION


def test_a_session_the_watchdog_calls_unsafe_is_not_resumed() -> None:
    recovered = _recover(_state(), _silence(resume_safe=False))

    assert recovered.agent_retry_intent.session_id is None


def test_a_session_that_goes_silent_again_after_a_resume_starts_fresh() -> None:
    resumed = _state().copy_with(agent_retry_intent=resume_agent_retry_intent(_SESSION))

    recovered = _recover(resumed, _silence())

    assert recovered.agent_retry_intent.session_id is None
    assert recovered.last_agent_session_id is None
