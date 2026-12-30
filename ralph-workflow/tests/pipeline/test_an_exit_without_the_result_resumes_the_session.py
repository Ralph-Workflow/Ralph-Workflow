from __future__ import annotations

import json
from typing import TYPE_CHECKING

from ralph.agents.invoke import AgentInvocationError
from ralph.config.enums import AgentTransport, JsonParserType
from ralph.config.general_config import GeneralConfig
from ralph.config.models import AgentConfig, UnifiedConfig
from ralph.display.context import make_display_context
from ralph.phases.required_artifacts import RequiredArtifact
from ralph.pipeline import apply_session_capture
from ralph.pipeline.agent_retry_intent import resume_agent_retry_intent
from ralph.pipeline.effect_executor import execute_agent_effect
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.pipeline.reducer import reduce
from ralph.pipeline.state import AgentChainState, PipelineState
from ralph.recovery.controller import RecoveryController
from ralph.workspace.scope import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps
from tests._session_fake_mcp_bridge import _FakeMcpBridge
from tests._session_registry_factory import _RegistryFactory

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from ralph.pipeline.attempt_finalizer import AttemptFinalization
    from ralph.recovery.attempt_outcome import AttemptOutcome

_AGENT = "pi/minimax/MiniMax-M3"
_SESSION = "01a2c577-f03a-7301-b78d-1b9010e97e5d"
_PROMPT = 'Submit with ralph_submit_md_artifact(artifact_type="development_result")'
_LINES_PAST_THE_KEPT_TAIL = 400


def _after_an_exit_without_the_result(
    tmp_path: Path, state: PipelineState, *, session_flag: str | None = "--session {}"
) -> PipelineState:
    def invoke(
        config: AgentConfig, prompt_file: str, *, options: object | None = None
    ) -> Iterable[object]:
        del config, prompt_file, options
        yield json.dumps({"type": "session", "version": 3, "id": _SESSION})
        for _ in range(_LINES_PAST_THE_KEPT_TAIL):
            yield json.dumps({"type": "turn_start"})

    def finalize(finalization: AttemptFinalization) -> AttemptOutcome:
        raise AssertionError(f"a clean exit has no invocation failure: {finalization}")

    display_context = make_display_context()
    _RegistryFactory._agent_config = AgentConfig(
        cmd="pi",
        json_parser=JsonParserType.PI,
        transport=AgentTransport.PI,
        session_flag=session_flag,
    )
    prompt_file = tmp_path / "PROMPT.md"
    prompt_file.write_text(_PROMPT, encoding="utf-8")
    event = execute_agent_effect(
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
        required_artifact=RequiredArtifact(
            phase="development",
            artifact_type="development_result",
            artifact_path=".agent/artifacts/development_result.md",
            markdown_path=None,
            normalizer=None,
        ),
    )
    recovered, _effects = reduce(apply_session_capture(state), event, None, RecoveryController())
    return recovered


def _development() -> PipelineState:
    return PipelineState(
        phase="development",
        phase_chains={"development": AgentChainState(agents=[_AGENT, "codex"], current_index=0)},
    )


def test_an_exit_without_the_result_resumes_the_agent_in_its_session(tmp_path: Path) -> None:
    recovered = _after_an_exit_without_the_result(tmp_path, _development())

    assert recovered.current_agent() == _AGENT
    assert recovered.agent_retry_intent.action == "resume"
    assert recovered.agent_retry_intent.session_id == _SESSION


def test_a_second_exit_without_the_result_starts_a_new_session(tmp_path: Path) -> None:
    resumed = _development().copy_with(agent_retry_intent=resume_agent_retry_intent(_SESSION))

    recovered = _after_an_exit_without_the_result(tmp_path, resumed)

    assert recovered.current_agent() == _AGENT
    assert recovered.agent_retry_intent.session_id is None


def test_an_agent_that_cannot_reopen_a_session_starts_a_new_one(tmp_path: Path) -> None:
    recovered = _after_an_exit_without_the_result(tmp_path, _development(), session_flag=None)

    assert recovered.agent_retry_intent.session_id is None
