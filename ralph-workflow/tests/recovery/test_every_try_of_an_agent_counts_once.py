from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from ralph.agents.invoke import AgentInactivityTimeoutError, AgentInvocationError
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport, JsonParserType
from ralph.config.general_config import GeneralConfig
from ralph.config.models import AgentConfig, UnifiedConfig
from ralph.display.context import make_display_context
from ralph.mcp.server import McpServerError
from ralph.pipeline.agent_entry_point import AgentEntryPoint
from ralph.pipeline.attempt_runner import run_agent_attempt
from ralph.pipeline.attempt_runner_deps import AttemptRunnerDeps, effect_attempt_invoke
from ralph.pipeline.effect_executor import execute_agent_effect
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.recovery.controller import RecoveryController, RecoveryControllerOptions
from ralph.workspace.probe import DefaultWorkspaceChangeProbe
from ralph.workspace.scope import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps
from tests._session_fake_mcp_bridge import _FakeMcpBridge
from tests._session_registry_factory import _RegistryFactory
from tests.recovery._scenario_harness import AgentAttemptResult, run_scenario
from tests.recovery.test_agent_failure_charge_once import (
    SHIPPED_SAME_AGENT_RETRIES,
    _cooldown_totals,
    _deps_factory_with_run_ledger,
    _model_validate_with_same_agent_retries,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path

    from ralph.workspace.fs import FsWorkspace

_ENDINGS: dict[str, Callable[[str], Exception | None]] = {
    "stalls": lambda agent: AgentInactivityTimeoutError(agent, 60.0),
    "ends without a result": lambda _agent: None,
    "breaks": lambda _agent: RuntimeError("the output could not be read"),
    "times out": lambda _agent: TimeoutError(110, "Connection timed out"),
    "loses its tools": lambda _agent: McpServerError("the tool server stopped", restart_count=0),
}
_IDLE = False
_WORKS = True


@pytest.mark.parametrize(
    ("tries", "limit"),
    [
        ([("stalls", _IDLE), ("ends without a result", _IDLE)], 3),
        ([("stalls", _IDLE), ("stalls", _IDLE), ("ends without a result", _IDLE)], 3),
        ([("ends without a result", _IDLE), ("stalls", _IDLE)], 3),
        ([("ends without a result", _IDLE)], 3),
        ([("stalls", _IDLE), ("breaks", _IDLE)], 3),
        ([("stalls", _IDLE), ("loses its tools", _IDLE)], 3),
        ([("times out", _IDLE)], 3),
        ([("times out", _IDLE), ("ends without a result", _IDLE)], 3),
        ([("times out", _WORKS)], 9),
        ([("stalls", _IDLE), ("ends without a result", _WORKS)], 9),
        ([("stalls", _IDLE), ("loses its tools", _WORKS)], 9),
        ([("stalls", _WORKS), ("ends without a result", _WORKS)], 9),
    ],
)
def test_an_agent_rests_after_the_allowed_number_of_tries_however_they_end(
    tmp_path: Path, tries: list[tuple[str, bool]], limit: int
) -> None:
    controller = RecoveryController(
        options=RecoveryControllerOptions(workspace_probe=DefaultWorkspaceChangeProbe())
    )

    def script(
        agent: str, _phase: str, attempt: int, _workspace: FsWorkspace
    ) -> AgentAttemptResult:
        if agent == "agent_b":
            return AgentAttemptResult(produce_artifact=True)
        ending, works = tries[(attempt - 1) % len(tries)]
        return AgentAttemptResult(modify_workspace=works, raise_error=_ENDINGS[ending](agent))

    with (
        patch.object(
            UnifiedConfig,
            "model_validate",
            _model_validate_with_same_agent_retries(SHIPPED_SAME_AGENT_RETRIES),
        ),
        patch(
            "tests.recovery._scenario_harness.make_test_pipeline_deps",
            _deps_factory_with_run_ledger(controller),
        ),
    ):
        outcome = run_scenario(tmp_path, script=script, controller=controller, max_iterations=40)

    assert outcome.invocations == ["agent_a"] * limit + ["agent_b"]
    assert _cooldown_totals(outcome.logs) == [limit]
    assert outcome.final_state.phase == "complete"


@pytest.mark.parametrize(
    "failure",
    [
        AgentInactivityTimeoutError("pi/minimax/MiniMax-M3", 60.0),
        RuntimeError("the output could not be read"),
    ],
    ids=["stalls", "breaks"],
)
def test_a_failed_try_counts_once_where_only_the_runner_keeps_the_count(
    tmp_path: Path, failure: Exception
) -> None:
    agent = "pi/minimax/MiniMax-M3"
    display_context = make_display_context()
    _RegistryFactory._agent_config = AgentConfig(
        cmd="pi", json_parser=JsonParserType.PI, transport=AgentTransport.PI
    )
    prompt_file = tmp_path / "PROMPT.md"
    prompt_file.write_text("Do the work", encoding="utf-8")
    controller = RecoveryController()
    config = UnifiedConfig(general=GeneralConfig(max_same_agent_retries=0))

    def invoke(
        _config: AgentConfig, _prompt_file: str, *, options: object | None = None
    ) -> Iterable[object]:
        del options
        raise failure

    result = run_agent_attempt(
        AgentEntryPoint.MAIN_PHASE_LOOP,
        effect=InvokeAgentEffect(
            agent_name=agent, phase="development", prompt_file=str(prompt_file)
        ),
        config=config,
        controller=controller,
        deps=AttemptRunnerDeps(
            invoke=effect_attempt_invoke(execute_agent_effect),
            clock=FakeClock(start=0.0),
            probe_runner=None,
            workspace_probe=DefaultWorkspaceChangeProbe(),
            connectivity=None,
        ),
        pipeline_deps=make_test_pipeline_deps(
            display_context,
            bridge=_FakeMcpBridge(),
            registry_factory=_RegistryFactory.from_config,
        ),
        workspace_scope=WorkspaceScope(tmp_path),
        display_context=display_context,
        invoke_agent=invoke,
        agent_invocation_error=AgentInvocationError,
    )

    assert len(result.attempt_outcomes) == 1
