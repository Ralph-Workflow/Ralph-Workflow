from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

from ralph.agents.invoke import AgentInvocationError
from ralph.config.enums import AgentTransport, JsonParserType
from ralph.config.general_config import GeneralConfig
from ralph.config.models import AgentConfig, UnifiedConfig
from ralph.display.context import make_display_context
from ralph.phases.required_artifacts import RequiredArtifact, retry_hint_path
from ralph.pipeline.effect_executor import execute_agent_effect
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.pipeline.events import AgentFailureEvent
from ralph.project_policy.analysis import read_analysis_decision
from ralph.project_policy.markers import CANONICAL_DIR
from ralph.project_policy.pipeline_graph import PHASE_ANALYSIS
from ralph.workspace.fs import FsWorkspace
from ralph.workspace.scope import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps
from tests._session_fake_mcp_bridge import _FakeMcpBridge
from tests._session_registry_factory import _RegistryFactory

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

_TYPE = "policy_remediation_analysis_decision"
_RESULT = f".agent/artifacts/{_TYPE}.md"
_FILE = f".agent/tmp/{_TYPE}.md"
_DRAFT = f".agent/artifacts/.{_TYPE}.draft.md"


def _approval(*guards: str) -> str:
    items = "".join(
        f"- [PR-{index}] Criterion: guard rail `{guard}`. Expected observation: its seed fails. "
        "Verdict: met. Evidence: seed exited 1. Location: policy.md:3.\n"
        for index, guard in enumerate(guards, 1)
    )
    return (
        f"---\ntype: {_TYPE}\nstatus: completed\n---\n\n## Summary\n\n- [SUM-1] Judged.\n"
        f"\n## Criterion Verdicts\n\n{items}"
    )


_COMPLETE = _approval("sh tools/a.sh", "make lint")
_WITHOUT_A_VERDICT = _approval("make lint")


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    _write(
        tmp_path / CANONICAL_DIR / "linting-policy.md",
        "## Guard inventory\n\n"
        "| Guard | Owner | Protected outcome | Detected condition | Claim scope | Enforcement "
        "| Retirement trigger |\n|---|---|---|---|---|---|---|\n"
        "| Script | Owner | outcome | condition | scope | deterministic: sh tools/a.sh | never |\n"
        "| Lint | Owner | outcome | condition | scope | deterministic: make lint | never |\n",
    )
    return tmp_path


def _counts_as_done(root: Path, files: dict[str, str], *, exit_code: int = 0) -> bool:
    def invoke(
        config: AgentConfig, prompt_file: str, *, options: object | None = None
    ) -> Iterable[object]:
        del config, prompt_file, options
        for name, content in files.items():
            _write(root / name, content)
        yield "{}"
        if exit_code:
            raise AgentInvocationError("codex", exit_code, "the agent broke off")

    display_context = make_display_context()
    _RegistryFactory._agent_config = AgentConfig(
        cmd="codex", json_parser=JsonParserType.CODEX, transport=AgentTransport.CODEX
    )
    _write(root / "PROMPT.md", f'Submit with ralph_submit_md_artifact(artifact_type="{_TYPE}")')
    event = execute_agent_effect(
        InvokeAgentEffect(
            agent_name="codex/model", phase=PHASE_ANALYSIS, prompt_file=str(root / "PROMPT.md")
        ),
        UnifiedConfig(general=GeneralConfig(max_same_agent_retries=0)),
        make_test_pipeline_deps(
            display_context,
            bridge=_FakeMcpBridge(),
            registry_factory=_RegistryFactory.from_config,
        ),
        WorkspaceScope(root),
        display_context=display_context,
        invoke_agent=invoke,
        agent_invocation_error=AgentInvocationError,
        attempt_finalizer=None,
        required_artifact=RequiredArtifact(
            phase=PHASE_ANALYSIS,
            artifact_type=_TYPE,
            artifact_path=_RESULT,
            markdown_path=None,
            normalizer=None,
        ),
    )
    return not isinstance(event, AgentFailureEvent)


@pytest.mark.parametrize("exit_code", [0, 1])
def test_a_result_written_straight_to_its_place_passes_the_same_check(
    project: Path, exit_code: int
) -> None:
    assert _counts_as_done(project, {_RESULT: _WITHOUT_A_VERDICT}, exit_code=exit_code) is False

    assert read_analysis_decision(FsWorkspace(project)).artifact_missing is True
    assert (project / _DRAFT).read_text(encoding="utf-8") == _WITHOUT_A_VERDICT
    hint = (project / retry_hint_path(PHASE_ANALYSIS)).read_text(encoding="utf-8")
    assert "sh tools/a.sh" in hint


@pytest.mark.parametrize(("name", "exit_code"), [(_RESULT, 0), (_RESULT, 1), (_FILE, 0)])
def test_a_complete_result_counts_wherever_the_agent_left_it(
    project: Path, name: str, exit_code: int
) -> None:
    assert _counts_as_done(project, {name: _COMPLETE}, exit_code=exit_code) is True

    assert read_analysis_decision(FsWorkspace(project)).status == "completed"


def test_a_result_that_was_there_before_the_attempt_is_left_alone(project: Path) -> None:
    _write(project / _RESULT, _WITHOUT_A_VERDICT)
    os.utime(project / _RESULT, (1, 1))

    assert _counts_as_done(project, {}) is False

    assert not (project / _DRAFT).exists()
