from __future__ import annotations

from typing import TYPE_CHECKING

from ralph.agents.idle_watchdog import WatchdogFireReason
from ralph.agents.invoke import (
    AgentInactivityTimeoutError,
    AgentInvocationError,
    InactivityTimeoutOpts,
)
from ralph.config.general_config import GeneralConfig
from ralph.config.models import AgentConfig, UnifiedConfig
from ralph.display.context import make_display_context
from ralph.pipeline import apply_session_capture
from ralph.pipeline.agent_retry_intent import resume_agent_retry_intent
from ralph.pipeline.effect_executor import execute_agent_effect
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.pipeline.events import PipelineEvent
from ralph.pipeline.reducer import reduce
from ralph.pipeline.state import AgentChainState, PipelineState
from ralph.recovery.attempt_facts import TerminationIssuer
from ralph.recovery.attempt_outcome import AttemptOutcome
from ralph.recovery.attempt_outcome_kind import AttemptOutcomeKind
from ralph.recovery.controller import RecoveryController
from ralph.workspace.scope import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps
from tests._session_fake_mcp_bridge import _FakeMcpBridge
from tests._session_registry_factory import _RegistryFactory

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from ralph.pipeline.attempt_finalizer import AttemptFinalization

_AGENT = "pi/minimax/MiniMax-M3"
_SESSION = "01a2c4d5-5a61-7217-9b06-d7ebc3b6a587"


def _after_a_silent_kill(
    tmp_path: Path, state: PipelineState, *, resume_safe: bool = True
) -> PipelineState:
    def invoke(
        config: AgentConfig, prompt_file: str, *, options: object | None = None
    ) -> Iterable[object]:
        del config, prompt_file, options
        raise AgentInactivityTimeoutError(
            _AGENT,
            300.0,
            opts=InactivityTimeoutOpts(
                reason=WatchdogFireReason.NO_OUTPUT_DEADLINE,
                session_resume_safe=resume_safe,
                resumable_session_id=_SESSION,
            ),
        )

    def finalize(_finalization: AttemptFinalization) -> AttemptOutcome:
        return AttemptOutcome(
            kind=AttemptOutcomeKind.RUNTIME_ENDED,
            issuer=TerminationIssuer.SUPERVISOR_IDLE,
            verdict=None,
            reason="runtime_issued_termination_is_not_agent_fault",
        )

    display_context = make_display_context()
    _RegistryFactory._agent_config = AgentConfig(cmd=_AGENT, output_flag="--json-stream")
    prompt_file = tmp_path / "PROMPT.md"
    prompt_file.write_text("implement the task", encoding="utf-8")
    execute_agent_effect(
        InvokeAgentEffect(agent_name=_AGENT, phase="development", prompt_file=str(prompt_file)),
        UnifiedConfig(general=GeneralConfig(max_same_agent_retries=2)),
        make_test_pipeline_deps(
            display_context,
            bridge=_FakeMcpBridge(),
            registry_factory=_RegistryFactory.from_config,
        ),
        WorkspaceScope(tmp_path),
        display_context=display_context,
        state=state,
        invoke_agent=invoke,
        agent_invocation_error=AgentInvocationError,
        attempt_finalizer=finalize,
    )
    recovered, _effects = reduce(
        apply_session_capture(state), PipelineEvent.AGENT_FAILURE, None, RecoveryController()
    )
    return recovered


def _development() -> PipelineState:
    return PipelineState(
        phase="development",
        phase_chains={"development": AgentChainState(agents=[_AGENT, "codex"], current_index=0)},
    )


def test_a_kill_the_runtime_issued_resumes_the_same_agent_in_its_session(tmp_path: Path) -> None:
    recovered = _after_a_silent_kill(tmp_path, _development())

    assert recovered.current_agent() == _AGENT
    assert recovered.agent_retry_intent.action == "resume"
    assert recovered.agent_retry_intent.session_id == _SESSION


def test_a_kill_in_an_already_resumed_session_does_not_resume_it_again(tmp_path: Path) -> None:
    resumed = _development().copy_with(agent_retry_intent=resume_agent_retry_intent(_SESSION))

    recovered = _after_a_silent_kill(tmp_path, resumed)

    assert recovered.agent_retry_intent.session_id is None


def test_a_runtime_kill_with_an_unsafe_session_does_not_resume_it(tmp_path: Path) -> None:
    recovered = _after_a_silent_kill(tmp_path, _development(), resume_safe=False)

    assert recovered.agent_retry_intent.session_id is None
