from __future__ import annotations

import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from ralph.agents.invoke import AgentInvocationError
from ralph.agents.timeout_clock import FakeClock
from ralph.config.models import AgentConfig, GeneralConfig, UnifiedConfig
from ralph.display.context import make_display_context
from ralph.pipeline import effect_executor as effect_executor_module
from ralph.pipeline.agent_chain_state import AgentChainState
from ralph.pipeline.agent_retry_intent import AgentRetryIntent
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.pipeline.events import PipelineEvent
from ralph.pipeline.reducer import reduce
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import load_policy
from ralph.recovery.agent_unavailability_tracker import UnavailabilityEntry
from ralph.recovery.controller import RecoveryController, RecoveryControllerOptions
from ralph.recovery.unavailability_reason import UnavailabilityReason
from ralph.workspace import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps

if TYPE_CHECKING:
    import pytest

    from ralph.policy.models import PipelinePolicy


def _minimal_policy() -> PipelinePolicy:
    with tempfile.TemporaryDirectory() as directory:
        return load_policy(Path(directory) / ".agent").pipeline


def _controller() -> RecoveryController:
    return RecoveryController(
        options=RecoveryControllerOptions(cycle_cap=10, clock=FakeClock(start=0.0))
    )


def test_agent_that_cannot_be_found_cools_down_on_its_first_failure() -> None:
    state = PipelineState(
        phase="development",
        phase_chains={
            "development": AgentChainState(agents=["claude", "missing", "agy"], current_index=1)
        },
        agent_retry_intent=AgentRetryIntent(
            failure_reason=effect_executor_module.AGENT_NOT_FOUND_REASON,
            skip_same_agent_retries=True,
            failed_agent_name="missing",
        ),
    )
    controller = _controller()

    reduce(state, PipelineEvent.AGENT_FAILURE, _minimal_policy(), recovery=controller)

    assert controller.unavailability_store.is_available("development", "missing") is False
    assert controller.preferred_agent_index("development", ["missing", "agy"]).agent == "agy"


def test_run_waits_for_cooldown_when_the_missing_agent_was_the_last_one_available() -> None:
    cooling = UnavailabilityEntry(
        unavailable_until_ms=500_000,
        reason=UnavailabilityReason.UNPRODUCTIVE_LIMIT,
        attempt=0,
        base_backoff_ms=500_000,
        max_backoff_ms=600_000,
    )
    controller = RecoveryController(
        options=RecoveryControllerOptions(
            cycle_cap=10,
            clock=FakeClock(start=0.0),
            unavailability_entries={"other": cooling},
        )
    )
    state = PipelineState(
        phase="development",
        phase_chains={"development": AgentChainState(agents=["other", "missing"], current_index=1)},
        agent_retry_intent=AgentRetryIntent(
            failure_reason=effect_executor_module.AGENT_NOT_FOUND_REASON,
            skip_same_agent_retries=True,
            failed_agent_name="missing",
        ),
    )

    reduced, _ = reduce(state, PipelineEvent.AGENT_FAILURE, _minimal_policy(), recovery=controller)

    assert reduced.phase == "development"
    assert reduced.is_waiting_state is True


def _registry_factory(config: object) -> object:
    del config
    agent_config = AgentConfig(cmd="codex exec", output_flag="--json")

    class _Registry:
        def get(self, name: str) -> AgentConfig | None:
            del name
            return agent_config

    return _Registry()


def test_missing_agent_executable_is_reported_as_agent_not_found(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def fake_materialize_master_prompt(
        workspace_root: Path,
        name: str,
        default_product_criteria: str | None = None,
        worker_namespace: Path | None = None,
    ) -> str:
        del workspace_root, name, default_product_criteria, worker_namespace
        return str(tmp_path / "MASTER_PROMPT.md")

    def missing_executable(*_args: object, **_kwargs: object) -> list[str]:
        raise FileNotFoundError(2, "No such file or directory", "codex")

    exception_calls: list[str] = []
    monkeypatch.setattr(
        effect_executor_module.logger,
        "exception",
        lambda message, *_a: exception_calls.append(str(message)),
    )
    effect_executor_module.pop_last_captured_retry_intent()

    result = effect_executor_module.execute_agent_effect(
        InvokeAgentEffect(agent_name="codex/gpt", phase="development", prompt_file="dev.md"),
        UnifiedConfig(general=GeneralConfig(agent_idle_timeout_seconds=300.0)),
        make_test_pipeline_deps(
            display_context=make_display_context(),
            master_prompt_materializer=fake_materialize_master_prompt,
            registry_factory=_registry_factory,
        ),
        WorkspaceScope(tmp_path),
        display_context=make_display_context(),
        invoke_agent=missing_executable,
        agent_invocation_error=AgentInvocationError,
        attempt_finalizer=None,
    )

    intent = effect_executor_module.pop_last_captured_retry_intent()
    assert result == PipelineEvent.AGENT_FAILURE
    assert exception_calls == []
    assert intent.failure_reason == effect_executor_module.AGENT_NOT_FOUND_REASON
    assert intent.skip_same_agent_retries is True
    assert intent.failed_agent_name == "codex/gpt"
