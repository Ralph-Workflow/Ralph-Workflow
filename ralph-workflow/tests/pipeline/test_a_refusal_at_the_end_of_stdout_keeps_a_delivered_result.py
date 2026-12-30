from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import pytest

from ralph.agents.invoke import AgentInvocationError
from ralph.config.enums import AgentTransport
from ralph.config.general_config import GeneralConfig
from ralph.config.models import AgentConfig, UnifiedConfig
from ralph.display.context import make_display_context
from ralph.phases.required_artifacts import RequiredArtifact, resolve_phase_required_artifact
from ralph.pipeline import effect_executor as effect_executor_module
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.pipeline.events import PipelineEvent
from ralph.policy.loader import load_policy
from ralph.workspace.scope import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps
from tests._session_fake_mcp_bridge import _FakeMcpBridge
from tests._session_registry_factory import _RegistryFactory

if TYPE_CHECKING:
    from collections.abc import Iterator

    from ralph.pipeline.factory import ArtifactRequirementsResolverFn
    from ralph.policy.models import ArtifactsPolicy, PipelinePolicy, PolicyBundle

type _Written = Literal["result", "damaged result", "nothing"]

_RESULT = "---\ntype: development_result\nstatus: completed\n---\n"
_PROMPT = (
    "implement the task\n\n"
    'Submit it with `ralph_submit_md_artifact` using `artifact_type` set to "development_result".\n'
)
_REFUSAL_FRAMES = [
    json.dumps(frame)
    for frame in (
        {"type": "error", "message": "You've hit your usage limit."},
        {"type": "turn.failed", "error": {"message": "You've hit your usage limit."}},
    )
]


@lru_cache(maxsize=1)
def _policy() -> PolicyBundle:
    return load_policy(Path(__file__).resolve().parents[2] / "ralph" / "policy" / "defaults")


def _optional_artifact(
    pipeline_policy: PipelinePolicy,
    artifacts_policy: ArtifactsPolicy,
    *,
    phase: str,
    drain: str | None = None,
) -> RequiredArtifact | None:
    del pipeline_policy, artifacts_policy, drain
    return RequiredArtifact(
        phase=phase,
        artifact_type="development_result",
        artifact_path=".agent/artifacts/development_result.md",
        markdown_path=None,
        normalizer=None,
        artifact_required=False,
    )


def _no_artifact(
    pipeline_policy: PipelinePolicy,
    artifacts_policy: ArtifactsPolicy,
    *,
    phase: str,
    drain: str | None = None,
) -> RequiredArtifact | None:
    del pipeline_policy, artifacts_policy, phase, drain
    return None


def _run(
    workspace: Path,
    written: _Written,
    *,
    resolver: ArtifactRequirementsResolverFn = resolve_phase_required_artifact,
) -> tuple[object, list[Exception]]:
    prompt = workspace / "PROMPT.md"
    prompt.write_text(_PROMPT, encoding="utf-8")
    artifact = workspace / ".agent" / "artifacts" / "development_result.md"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    errors: list[Exception] = []

    def _agent(config: AgentConfig, prompt_file: str, *, options: object) -> Iterator[str]:
        del config, prompt_file, options
        if written != "nothing":
            artifact.write_text(_RESULT if written == "result" else "---\n", encoding="utf-8")
        yield from _REFUSAL_FRAMES

    _RegistryFactory._agent_config = AgentConfig(cmd="codex", transport=AgentTransport.CODEX)
    display_context = make_display_context()
    result = effect_executor_module.execute_agent_effect(
        InvokeAgentEffect(agent_name="codex", phase="development", prompt_file=str(prompt)),
        UnifiedConfig(general=GeneralConfig(max_retries=0, max_same_agent_retries=0)),
        make_test_pipeline_deps(
            display_context=display_context,
            bridge=_FakeMcpBridge(),
            registry_factory=_RegistryFactory.from_config,
            artifact_requirements_resolver=resolver,
        ),
        WorkspaceScope(workspace),
        display_context=display_context,
        invoke_agent=_agent,
        agent_invocation_error=AgentInvocationError,
        agent_invocation_error_sink=errors.append,
        policy_bundle=_policy(),
        attempt_finalizer=None,
    )
    return result, errors


def _assert_refused(outcome: tuple[object, list[Exception]]) -> None:
    result, errors = outcome
    assert result == PipelineEvent.AGENT_FAILURE
    assert errors
    assert all("its provider reported it unavailable" in str(error) for error in errors)


def test_a_result_delivered_before_the_refusal_counts(tmp_path: Path) -> None:
    assert _run(tmp_path, "result") == (PipelineEvent.AGENT_SUCCESS, [])


@pytest.mark.parametrize("written", ["nothing", "damaged result"])
def test_a_refusal_without_a_valid_result_still_fails_the_attempt(
    tmp_path: Path, written: _Written
) -> None:
    _assert_refused(_run(tmp_path, written))


def test_a_result_of_an_earlier_attempt_does_not_hide_the_refusal(tmp_path: Path) -> None:
    assert _run(tmp_path, "result") == (PipelineEvent.AGENT_SUCCESS, [])

    _assert_refused(_run(tmp_path, "nothing"))


@pytest.mark.parametrize("resolver", [_optional_artifact, _no_artifact])
def test_a_phase_that_requires_no_artifact_still_fails_on_the_refusal(
    tmp_path: Path, resolver: ArtifactRequirementsResolverFn
) -> None:
    _assert_refused(_run(tmp_path, "result", resolver=resolver))
