from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest

from ralph.git.commit_result import CommitCreationResult, CommitCreationStatus
from ralph.phases import PhaseContext
from ralph.phases.execution import handle_execution_phase
from ralph.pipeline.commit_executor import execute_commit_effect
from ralph.pipeline.effects import CommitEffect, InvokeAgentEffect
from ralph.pipeline.events import ExecutionResultEvent
from ralph.pipeline.phase_entry_cleaner import clear_phase_entry_drains
from ralph.policy.loader import load_policy
from ralph.prompts.materialize import (
    PromptPhaseContext,
    PromptPhaseOptions,
    materialize_prompt_for_phase,
)
from ralph.prompts.types import SessionCapabilities, SessionDrain
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from ralph.policy.models import PolicyBundle

_BASE = "b" * 40
_COMMIT = "a" * 40
_RESULT_PATH = ".agent/artifacts/development_result.md"
_AFTER_DEVELOPMENT = (
    ("development_commit_review", "development"),
    ("development_commit", "development_commit_review"),
    ("development_analysis", "development_commit"),
    ("development", "development_analysis"),
)
_PLAN = """---
type: plan
---
## Summary
Test plan.

Intent: Implement A.
Coverage: feature
## Scope
- [SC-1] Implement A
  Category: feature
- [SC-2] Prove A
  Category: test
- [SC-3] Verify A
  Category: test
## Skills MCP
Skills: test-driven-development
## Steps
### [S-1] Implement A
Implement the change.

Type: file_change
Files:
- modify src/a.py
Verify: pytest tests/test_a.py -q
Expect: the focused test suite passes with exit code 0
## Critical Files
- [CF-1] src/a.py
  Action: modify
  Changes: implement A
## Risks
- [R-1] Regression
  Severity: medium
  Mitigation: Run tests.
## Verification
- [V-1] pytest -q
  Expect: tests pass
"""


def _result(status: str) -> str:
    return (
        f"---\ntype: development_result\nstatus: {status}\n---\n## Summary\n"
        "- [SUM-1] Built half of it.\n## Files Changed\n- [FC-1] src/a.py\n"
        "## Next Steps\n- [NEXT-1] Build the rest.\n"
    )


@lru_cache(maxsize=1)
def _bundle() -> PolicyBundle:
    return load_policy(Path(__file__).resolve().parents[1] / "ralph" / "policy" / "defaults")


def _enter(workspace: FsWorkspace, phase: str, previous: str) -> None:
    bundle = _bundle()
    clear_phase_entry_drains(workspace, phase, previous, bundle.pipeline, bundle.artifacts)


def _submit_plan(workspace: FsWorkspace, plan: str) -> None:
    workspace.write(".agent/artifacts/plan.md", plan)
    workspace.write(".agent/PLAN.md", plan)


def _develop(workspace: FsWorkspace, status: str) -> None:
    workspace.write(_RESULT_PATH, _result(status))
    workspace.write(".agent/DEVELOPMENT_RESULT.md", _result(status))
    bundle = _bundle()
    context = PhaseContext.construct(
        workspace=workspace,
        registry=MagicMock(),
        chain_manager=MagicMock(),
        pipeline_policy=bundle.pipeline,
        artifacts_policy=bundle.artifacts,
        agents_policy=bundle.agents,
        console=None,
    )
    effect = InvokeAgentEffect(agent_name="dev", phase="development", prompt_file="PROMPT.md")
    assert handle_execution_phase(effect, context) == [
        ExecutionResultEvent(phase="development", status=status)
    ]


def _commit(root: Path) -> None:
    message = root / ".agent" / "artifacts" / "commit_message.md"
    message.write_text("---\ntype: commit\nsubject: fix: update file\n---\n", encoding="utf-8")
    execute_commit_effect(
        CommitEffect(message_file=str(message)),
        root,
        create_commit_fn=lambda *_args, **_kwargs: CommitCreationResult(
            CommitCreationStatus.CREATED, sha=_COMMIT
        ),
        stage_all_fn=lambda *_args, **_kwargs: None,
        has_commit_work_fn=lambda _root: True,
        render_commit_message_fn=lambda *_args: None,
        has_residual_work_fn=lambda _root: False,
    )


def _developer_prompt(workspace: FsWorkspace, previous: str) -> str:
    bundle = _bundle()
    path = materialize_prompt_for_phase(
        PromptPhaseContext(
            phase="development",
            workspace=workspace,
            pipeline_policy=bundle.pipeline,
            session_caps=SessionCapabilities.defaults_for_drain(SessionDrain.DEVELOPMENT),
            workspace_root=Path(workspace.absolute_path(".")),
        ),
        PromptPhaseOptions(artifacts_policy=bundle.artifacts, previous_phase=previous),
    )
    return workspace.read(path)


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FsWorkspace:
    monkeypatch.setattr("ralph.phases.execution.get_head_sha", lambda _root: _BASE)
    monkeypatch.setattr("ralph.pipeline.commit_executor.get_head_sha", lambda _root: _BASE)
    _bundle()
    created = FsWorkspace(tmp_path)
    created.write("PROMPT.md", "Do the work")
    _submit_plan(created, _PLAN)
    return created


@pytest.mark.parametrize("something_to_commit", [True, False])
def test_a_partial_result_reaches_the_next_pass_on_its_plan(
    workspace: FsWorkspace, tmp_path: Path, *, something_to_commit: bool
) -> None:
    _develop(workspace, "partial")
    for phase, previous in _AFTER_DEVELOPMENT:
        _enter(workspace, phase, previous)
        if phase == "development_commit" and something_to_commit:
            _commit(tmp_path)

    prompt = _developer_prompt(workspace, "development_analysis")

    assert "Built half of it." in prompt
    assert "It was written on top of commit bbbbbbbbbbbb" in prompt
    assert ("The commit Ralph made after it is aaaaaaaaaaaa" in prompt) is something_to_commit
    assert ("Ralph has made no commit after it." in prompt) is not something_to_commit


@pytest.mark.parametrize("interrupted_before_entry", [False, True])
def test_a_new_plan_ends_the_partial_result_of_the_old_one(
    workspace: FsWorkspace, *, interrupted_before_entry: bool
) -> None:
    _develop(workspace, "partial")
    _enter(workspace, "planning", "development")
    _submit_plan(workspace, _PLAN.replace("Implement the change.", "Implement another change."))
    if not interrupted_before_entry:
        _enter(workspace, "development", "planning_analysis")

    assert "Built half of it." not in _developer_prompt(workspace, "planning_analysis")


def test_a_completed_result_ends_the_partial_one(workspace: FsWorkspace, tmp_path: Path) -> None:
    _develop(workspace, "partial")
    _develop(workspace, "completed")
    _enter(workspace, "development_commit", "development_commit_review")
    _commit(tmp_path)

    assert "Built half of it." not in _developer_prompt(workspace, "development_commit")
