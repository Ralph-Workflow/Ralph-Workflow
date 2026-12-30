from __future__ import annotations

from pathlib import Path

import pytest
from loguru import logger

import ralph.policy
from ralph.agents.invoke import (
    AgentInactivityTimeoutError,
    AgentInvocationError,
    InactivityTimeoutOpts,
)
from ralph.agents.watchdog_fire_reason import WatchdogFireReason
from ralph.config.models import AgentConfig, UnifiedConfig
from ralph.display.context import make_display_context
from ralph.pipeline.effect_executor import execute_agent_effect
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import load_policy
from ralph.recovery.attempt_outcome import AttemptOutcome
from ralph.recovery.attempt_outcome_kind import AttemptOutcomeKind
from ralph.workspace.scope import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps
from tests._session_fake_mcp_bridge import _FakeMcpBridge
from tests._session_registry_factory import _RegistryFactory

_FAILED = "Agent invocation failed"


def _messages_when_the_agent_ends(
    tmp_path: Path, reason: WatchdogFireReason, *, timebox_active: bool
) -> str:
    def invoke(*_args: object, **_kwargs: object) -> object:
        raise AgentInactivityTimeoutError(
            "opencode", 5355.0, [], InactivityTimeoutOpts(reason=reason)
        )

    display_context = make_display_context()
    _RegistryFactory._agent_config = AgentConfig(cmd="opencode")
    prompt_file = tmp_path / "PROMPT.md"
    prompt_file.write_text("implement the task", encoding="utf-8")
    messages: list[str] = []

    def capture(message: object) -> None:
        messages.append(str(message))

    sink_id = logger.add(capture, level="INFO")
    try:
        execute_agent_effect(
            InvokeAgentEffect(
                agent_name="opencode", phase="development", prompt_file=str(prompt_file)
            ),
            UnifiedConfig(),
            make_test_pipeline_deps(
                display_context,
                bridge=_FakeMcpBridge(),
                registry_factory=_RegistryFactory.from_config,
            ),
            WorkspaceScope(tmp_path),
            display_context=display_context,
            state=PipelineState(
                phase="development",
                dev_timebox_active=timebox_active,
                dev_timebox_consumed_seconds=45.0,
            ),
            policy_bundle=load_policy(Path(ralph.policy.__file__).parent / "defaults"),
            invoke_agent=invoke,
            agent_invocation_error=AgentInvocationError,
            attempt_finalizer=lambda _finalization: AttemptOutcome(
                kind=AttemptOutcomeKind.TASK_OR_ENVIRONMENT_FAILURE,
                issuer=None,
                verdict=None,
                reason="the session ended",
            ),
        )
    finally:
        logger.remove(sink_id)
    return "".join(messages)


def test_the_development_time_limit_is_told_with_what_follows(tmp_path: Path) -> None:
    told = _messages_when_the_agent_ends(
        tmp_path, WatchdogFireReason.SESSION_CEILING_EXCEEDED, timebox_active=True
    )

    assert (
        "Development time limit of 90 min reached: Ralph ended 'opencode' as planned and "
        "continues with development_commit_review"
    ) in told
    assert _FAILED not in told


@pytest.mark.parametrize(
    ("reason", "timebox_active"),
    [
        (WatchdogFireReason.NO_OUTPUT_DEADLINE, True),
        (WatchdogFireReason.SESSION_CEILING_EXCEEDED, False),
    ],
)
def test_every_other_stop_is_still_told_as_a_failure(
    tmp_path: Path, reason: WatchdogFireReason, timebox_active: bool
) -> None:
    told = _messages_when_the_agent_ends(tmp_path, reason, timebox_active=timebox_active)

    assert _FAILED in told
    assert "time limit" not in told
