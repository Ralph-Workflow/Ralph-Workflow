from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

import ralph.policy
from ralph.language_detector.models import ProjectStack
from ralph.mcp.artifacts.format_docs import materialize_all_format_docs
from ralph.phases.required_artifacts import build_required_artifacts
from ralph.pipeline.commit_executor import clear_phase_output_artifacts
from ralph.pipeline.phase_entry_cleaner import clear_phase_entry_drains
from ralph.policy.loader import load_policy
from ralph.project_policy.analysis import run_analysis_phase
from ralph.project_policy.remediation import run_remediation_phase
from ralph.prompts.materialize import (
    PromptPhaseContext,
    PromptPhaseOptions,
    materialize_prompt_for_phase,
)
from ralph.prompts.types import SessionCapabilities, SessionDrain
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.policy.models import PhaseDefinition

_POLICY = load_policy(Path(ralph.policy.__file__).parent / "defaults")
_AGENT_PATH = re.compile(r"\.agent/[\w./-]*\w")
_WRITTEN_BY_THE_AGENT = re.compile(r"document to `[^`]*`")
_DELETABLE_FILE_PATTERNS = re.compile(
    r"^## Ralph Workflow runtime artifact allowlist$.*?(?=^## )|^Eligible `delete_file` examples:[^\n]*",
    re.MULTILINE | re.DOTALL,
)


def _next_phases(phase: PhaseDefinition) -> set[str]:
    route = phase.transitions
    decisions = {decision.target for decision in phase.decisions.values()}
    named = {route.on_success, route.on_loopback, route.on_reject}
    return {name for name in named | decisions if name}


def _phase_entries() -> list[tuple[str | None, str]]:
    phases = _POLICY.pipeline.phases
    entries: list[tuple[str | None, str]] = [(None, _POLICY.pipeline.entry_phase)]
    for previous, definition in phases.items():
        if definition.role != "terminal":
            entries.extend(
                (previous, phase)
                for phase in sorted(_next_phases(definition))
                if phases[phase].role != "terminal"
            )
    return entries


def _missing_files(root: Path, prompt: str) -> list[str]:
    instructions = _DELETABLE_FILE_PATTERNS.sub("", _WRITTEN_BY_THE_AGENT.sub("", prompt))
    named = {match.group() for match in _AGENT_PATH.finditer(instructions)}
    return sorted(path for path in named if not (root / path).exists())


def _workspace_after_every_phase(root: Path) -> FsWorkspace:
    workspace = FsWorkspace(root)
    materialize_all_format_docs(root)
    workspace.write("PROMPT.md", "Improve the main screen")
    workspace.mkdirs(".agent/scratch")
    for artifact in build_required_artifacts(_POLICY.artifacts).values():
        text = f"---\ntype: {artifact.artifact_type}\nstatus: partial\n---\n\n## Summary\n- Done.\n"
        workspace.write(artifact.artifact_path, text)
        if artifact.markdown_path is not None:
            workspace.write(artifact.markdown_path, text)
    return workspace


@pytest.mark.parametrize(("previous_phase", "phase"), _phase_entries())
def test_a_phase_prompt_names_only_files_that_exist_when_its_agent_starts(
    tmp_path: Path, previous_phase: str | None, phase: str
) -> None:
    workspace = _workspace_after_every_phase(tmp_path)
    clear_phase_entry_drains(workspace, phase, previous_phase, _POLICY.pipeline, _POLICY.artifacts)
    prompt_path = materialize_prompt_for_phase(
        PromptPhaseContext(
            phase=phase,
            workspace=workspace,
            pipeline_policy=_POLICY.pipeline,
            session_caps=SessionCapabilities.defaults_for_drain(SessionDrain.DEVELOPMENT),
            workspace_root=tmp_path,
        ),
        PromptPhaseOptions(artifacts_policy=_POLICY.artifacts, previous_phase=previous_phase),
    )
    clear_phase_output_artifacts(
        workspace, phase, drain=_POLICY.pipeline.phases[phase].drain, policy_bundle=_POLICY
    )

    assert _missing_files(tmp_path, workspace.read(prompt_path)) == []


def test_a_policy_prompt_names_only_files_that_exist_when_its_agent_starts(tmp_path: Path) -> None:
    workspace = _workspace_after_every_phase(tmp_path)
    missing: dict[str, list[str]] = {}

    def agent(
        *, phase: str, prompt_path: str, progress_check: Callable[[], bool] | None = None
    ) -> bool:
        del progress_check
        missing[phase] = _missing_files(tmp_path, workspace.read(prompt_path))
        return True

    stack = ProjectStack(primary_language="Python")
    run_remediation_phase(workspace, stack, [], invoke_agent=agent)
    run_analysis_phase(workspace, stack, invoke_agent=agent)

    assert missing == {"policy_remediation": [], "policy_remediation_analysis": []}
