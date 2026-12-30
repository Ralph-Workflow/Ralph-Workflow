from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.language_detector import get_project_stack
from ralph.pipeline.state import PipelineState
from ralph.project_policy import cache, markers, preflight, validators
from ralph.project_policy.cli_integration import LoadResult, run_project_policy_readiness
from ralph.project_policy.models import ReadinessStatus
from ralph.workspace.fs import FsWorkspace
from ralph.workspace.memory import MemoryWorkspace
from ralph.workspace.scope import WorkspaceScope
from tests.project_policy.policy_corpus import seed_complete_corpus, stack

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.project_policy.analysis import InvokePolicyAgent
    from ralph.workspace.protocol import Workspace

_PATH = f"{markers.CANONICAL_DIR}verification-policy.md"
_FACT = "RALPH-FACT: authoritative_verify_command:"
_PROSE = "make verify (runs tools/check.sh .)"
_ROOT = "/test/unrunnable-verify-command"
_WORK = frozenset({"src/unfinished.py", "tests/new_test.py"})


def _corpus(value: str) -> MemoryWorkspace:
    workspace = MemoryWorkspace()
    seed_complete_corpus(workspace)
    _declare(workspace, value)
    return workspace


def _declare(workspace: Workspace, value: str) -> None:
    lines = workspace.read(_PATH).splitlines()
    replaced = [f"{_FACT} {value}" if line.startswith(_FACT) else line for line in lines]
    assert replaced != lines or f"{_FACT} {value}" in lines
    workspace.write(_PATH, "\n".join(replaced) + "\n")


def _verify_findings(workspace: Workspace) -> list[str]:
    return [
        f"{finding.missing_evidence} -> {finding.required_outcome}"
        for finding in validators.validate_readiness(workspace, stack())
        if finding.requirement_id.endswith("fact-authoritative_verify_command") and finding.blocking
    ]


def test_validation_refuses_a_command_with_prose_and_shows_the_corrected_line() -> None:
    findings = _verify_findings(_corpus(_PROSE))

    assert len(findings) == 1
    assert f"{_PATH}:" in findings[0]
    assert _PROSE in findings[0]
    assert f"{_FACT} make verify`" in findings[0]


@pytest.mark.parametrize(
    "value",
    [
        "make verify",
        "`make verify` (runs tools/check.sh .)",
        "npm run verify -- --grep '§ rules'",
        "RALPH-PENDING (assumed 2026-07-12); review trigger: once a build exists",
    ],
)
def test_validation_accepts_what_the_gate_can_run_and_what_is_deferred(value: str) -> None:
    assert _verify_findings(_corpus(value)) == []


def test_a_cached_ready_policy_still_reports_the_unrunnable_command() -> None:
    workspace = _corpus(_PROSE)
    cache.write_cache(workspace, stack(), ReadinessStatus.READY)

    result = preflight.run_policy_readiness_preflight(workspace, stack())

    assert result.status is ReadinessStatus.REMEDIATION_REQUIRED
    assert [finding.path for finding in result.findings] == [_PATH]


def _readiness(
    workspace: MemoryWorkspace, state: PipelineState | None
) -> tuple[list[str], list[str], list[frozenset[str]]]:
    rounds: list[str] = []
    emitted: list[str] = []
    kept_out_of_commits: list[frozenset[str]] = []

    def agent_for(ws: Workspace) -> InvokePolicyAgent:
        def invoke(*, phase: str, prompt_path: str, progress_check: object = None) -> bool:
            del prompt_path, progress_check
            rounds.append(phase)
            _declare(ws, "make verify")
            return True

        return invoke

    run_project_policy_readiness(
        load_result=LoadResult(
            config=UnifiedConfig(),
            workspace_scope=WorkspaceScope(root=_ROOT, allowed_roots=[_ROOT]),
            initial_state=state,
            policy_bundle=None,
            run_id="unrunnable-verify-command",
        ),
        display_context=make_display_context(),
        workspace_factory=lambda: workspace,
        emit_factory=emitted.append,
        is_tty=lambda: False,
        invoke_remediation_agent_factory=agent_for,
        catchup_factory=lambda _c, _r: None,
        recover_integration=lambda _s, _c: None,
        working_tree_snapshot=lambda _s: _WORK,
        commit_policy_updates=lambda _s, dirty: kept_out_of_commits.append(dirty or frozenset()),
        land_policy_round=lambda _s, _c, _d: None,
        land_readiness_commits=lambda _s, _c: None,
    )
    return rounds, emitted, kept_out_of_commits


@pytest.mark.parametrize("cached", [True, False])
def test_a_run_resumed_in_the_middle_of_a_cycle_keeps_its_place_and_its_work(cached: bool) -> None:
    workspace = _corpus(_PROSE)
    if cached:
        cache.write_cache(workspace, stack(), ReadinessStatus.READY)
    policy = workspace.read(_PATH)
    state = PipelineState(phase="development", policy_entry_phase="planning")
    before = state.model_dump()

    rounds, emitted, kept_out_of_commits = _readiness(workspace, state)

    assert rounds == []
    assert any("project check did not run" in line for line in emitted), emitted
    readiness = [line for line in emitted if line.startswith("project-policy-readiness: ready")]
    assert readiness == [
        "project-policy-readiness: ready except for the verify command, which cannot run "
        "(0 files updated)"
    ]
    assert workspace.read(_PATH) == policy
    assert all(kept >= _WORK for kept in kept_out_of_commits)
    assert state.model_dump() == before


@pytest.mark.parametrize(
    "state",
    [None, PipelineState(phase="planning", policy_entry_phase="planning")],
    ids=["fresh-start", "cycle-boundary"],
)
def test_a_fresh_start_or_a_cycle_boundary_repairs_it_and_leaves_other_work_alone(
    state: PipelineState | None,
) -> None:
    workspace = _corpus(_PROSE)
    cache.write_cache(workspace, stack(), ReadinessStatus.READY)

    rounds, _emitted, kept_out_of_commits = _readiness(workspace, state)

    assert "policy_remediation" in rounds
    assert _verify_findings(workspace) == []
    assert kept_out_of_commits
    assert all(kept >= _WORK for kept in kept_out_of_commits)


@pytest.mark.parametrize(
    ("value", "told"),
    [
        ("none \u2014 no build yet", True),
        ("RALPH-PENDING (assumed 2026-07-12); review trigger: once a build exists", True),
        ("make verify", False),
    ],
)
def test_a_project_without_a_check_is_told_so_once(value: str, told: bool) -> None:
    workspace = _corpus(value)
    cache.write_cache(workspace, stack(), ReadinessStatus.READY)

    _rounds, emitted, _kept = _readiness(workspace, None)

    assert sum("no project check" in line for line in emitted) == int(told), emitted
    assert "project-policy-readiness: ready (0 files updated)" in emitted


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ("git", *args), cwd=root, check=True, capture_output=True, text=True, timeout=20
    ).stdout


@pytest.mark.subprocess_e2e
@pytest.mark.parametrize("cached", [True, False])
def test_a_real_checkout_resumed_mid_cycle_keeps_its_uncommitted_work(
    tmp_git_repo: Path, cached: bool
) -> None:
    root = tmp_git_repo
    workspace = FsWorkspace(root)
    seed_complete_corpus(workspace)
    _declare(workspace, _PROSE)
    (root / "app.py").write_text("one = 1\n", encoding="utf-8")
    (root / ".gitignore").write_text(".agent/\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")
    (root / "app.py").write_text("one = 2\n", encoding="utf-8")
    (root / "staged.py").write_text("two = 2\n", encoding="utf-8")
    _git(root, "add", "staged.py")
    (root / "untracked.py").write_text("three = 3\n", encoding="utf-8")
    if cached:
        cache.write_cache(workspace, get_project_stack(workspace), ReadinessStatus.READY)
    state = PipelineState(phase="development", policy_entry_phase="planning")
    before = _git(root, "status", "--porcelain"), _git(root, "diff", "HEAD")
    rounds: list[str] = []
    emitted: list[str] = []

    def agent_for(_ws: Workspace) -> InvokePolicyAgent:
        def invoke(*, phase: str, prompt_path: str, progress_check: object = None) -> bool:
            del prompt_path, progress_check
            rounds.append(phase)
            return True

        return invoke

    run_project_policy_readiness(
        load_result=LoadResult(
            config=UnifiedConfig(),
            workspace_scope=WorkspaceScope(root=root, allowed_roots=[root]),
            initial_state=state,
            policy_bundle=None,
            run_id="unrunnable-verify-command-real",
        ),
        display_context=make_display_context(),
        emit_factory=emitted.append,
        is_tty=lambda: False,
        invoke_remediation_agent_factory=agent_for,
        catchup_factory=lambda _c, _r: None,
        recover_integration=lambda _s, _c: None,
        land_readiness_commits=lambda _s, _c: None,
    )

    assert rounds == []
    assert any("project check did not run" in line for line in emitted), emitted
    assert (_git(root, "status", "--porcelain"), _git(root, "diff", "HEAD")) == before
    touched = _git(root, "log", "--format=", "--name-only", "-1").split()
    assert not {"staged.py", "untracked.py"} & set(touched)
