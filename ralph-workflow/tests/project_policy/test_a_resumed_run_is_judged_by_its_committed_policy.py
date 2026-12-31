from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.pipeline.state import PipelineState
from ralph.project_policy import cli_integration
from ralph.project_policy.pipeline_graph import PHASE_REMEDIATION
from ralph.project_policy.remediation import RemediationInvocationError
from ralph.project_policy.verify_command import VERIFICATION_POLICY_RELPATH
from ralph.workspace.fs import FsWorkspace
from ralph.workspace.scope import WorkspaceScope
from tests.project_policy.policy_corpus import seed_complete_corpus

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.project_policy.analysis import InvokePolicyAgent
    from ralph.workspace.protocol import Workspace

pytestmark = pytest.mark.subprocess_e2e

_WHOLE = "verification_budget_overage: none"
_GAP = "verification_budget_overage: 0s, within budget"
_GAP_ID = "overage-malformed"
_CITATION = "see tmp/run.ndjson:12\n"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ("git", *args), cwd=root, check=True, capture_output=True, text=True
    ).stdout


def _with_a_gap(root: Path) -> None:
    policy = root / VERIFICATION_POLICY_RELPATH
    text = policy.read_text(encoding="utf-8")
    assert _WHOLE in text
    policy.write_text(text.replace(_WHOLE, _GAP), encoding="utf-8")


def _start(root: Path, state: PipelineState | None) -> tuple[list[str], str]:
    rounds: list[str] = []
    said: list[str] = []

    def _agent_for(_workspace: Workspace) -> InvokePolicyAgent:
        def _agent(*, phase: str, prompt_path: str, progress_check: object = None) -> bool:
            del prompt_path, progress_check
            rounds.append(phase)
            raise RemediationInvocationError("one round is enough")

        return _agent

    cli_integration.run_project_policy_readiness(
        load_result=cli_integration.LoadResult(
            config=UnifiedConfig(),
            workspace_scope=WorkspaceScope(root=str(root), allowed_roots=[str(root)]),
            initial_state=state,
            policy_bundle=None,
            run_id="test-resume",
        ),
        display_context=make_display_context(),
        emit_factory=said.append,
        invoke_remediation_agent_factory=_agent_for,
        is_tty=lambda: False,
        recover_integration=lambda _scope, _config: None,
        commit_policy_updates=lambda _scope, _dirty: (),
        land_policy_round=lambda _scope, _config, _dirty: (),
        land_readiness_commits=lambda _scope, _config: None,
    )
    return rounds, "\n".join(said)


@pytest.fixture
def project(tmp_git_repo: Path) -> Path:
    root = tmp_git_repo
    seed_complete_corpus(FsWorkspace(root))
    (root / "notes.txt").write_text("notes\n", encoding="utf-8")
    (root / ".gitignore").write_text(".agent/\n", encoding="utf-8")
    _git(root, "add", "--all")
    _git(root, "commit", "--quiet", "-m", "policy")
    return root


_IN_DEVELOPMENT = PipelineState(phase="development", policy_entry_phase="planning")
_IN_PLANNING = PipelineState(phase="planning", policy_entry_phase="planning")


def test_uncommitted_development_work_starts_no_policy_round(project: Path) -> None:
    _with_a_gap(project)
    (project / "notes.txt").write_text(_CITATION, encoding="utf-8")
    before = _git(project, "status", "--porcelain")

    rounds, said = _start(project, _IN_DEVELOPMENT)

    assert rounds == []
    (line,) = [line for line in said.splitlines() if _GAP_ID in line]
    assert "notes.txt" in line
    assert "wait for the next start in planning, or a fresh start" in line
    assert _git(project, "status", "--porcelain") == before

    assert _start(project, _IN_PLANNING)[0][:1] == [PHASE_REMEDIATION]


def test_a_policy_file_deleted_by_development_starts_no_policy_round(project: Path) -> None:
    (project / VERIFICATION_POLICY_RELPATH).rename(project / "moved.md")
    _git(project, "add", "--all")

    rounds, said = _start(project, _IN_DEVELOPMENT)

    assert rounds == []
    assert "the committed policy does not have these gaps" in said


def test_a_gap_in_the_committed_policy_still_starts_a_round(project: Path) -> None:
    _with_a_gap(project)
    _git(project, "commit", "--quiet", "-am", "gap")
    policy = project / VERIFICATION_POLICY_RELPATH
    policy.write_text(policy.read_text(encoding="utf-8") + "\nmore\n", encoding="utf-8")

    assert _start(project, _IN_DEVELOPMENT)[0][:1] == [PHASE_REMEDIATION]


def test_a_fresh_start_repairs_uncommitted_gaps(project: Path) -> None:
    _with_a_gap(project)

    assert _start(project, None)[0][:1] == [PHASE_REMEDIATION]
