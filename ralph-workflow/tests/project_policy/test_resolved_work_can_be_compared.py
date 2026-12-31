from __future__ import annotations

import shlex
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from loguru import logger

from ralph.agents.registry import AgentRegistry
from ralph.cli.commands.run import invalidate_pipeline_state_if_prompt_changed
from ralph.config.enums import Verbosity
from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.git.git_run_result import GitRunResult
from ralph.git.merge import stage_paths, unmerged_paths
from ralph.pipeline import checkpoint, runner
from ralph.pipeline.effects import (
    CommitEffect,
    ExhaustedAnalysisPhaseAdvanceEffect,
    InvokeAgentEffect,
)
from ralph.pipeline.events import AnalysisDecisionEvent, PipelineEvent
from ralph.pipeline.retry_diagnostic import (
    RetryDiagnosticHooks,
    run_owned_integration_conflict_resolution,
)
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import cached_default_policy_bundle
from ralph.project_policy import development_set_aside
from ralph.project_policy.cli_integration import LoadResult
from ralph.project_policy.development_set_aside import (
    development_work_set_aside,
    finish_late_restore,
    stash_behind_conflict,
    warn_of_work_left_in_a_stash,
)
from ralph.project_policy.restored_work import (
    forget_resolved_work,
    remember_resolved_work,
    resolved_work_for_analysis,
)
from ralph.project_policy.round_landing import agent_round_landing
from ralph.prompts.materialize import (
    PromptPhaseContext,
    PromptPhaseOptions,
    materialize_prompt_for_phase,
)
from ralph.prompts.types import SessionCapabilities, SessionDrain
from ralph.recovery.controller import RecoveryController
from ralph.workspace import FsWorkspace
from ralph.workspace.scope import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps
from tests.scenarios._run_soak import WORK_FILE, AgentCall, Interrupt, SoakRun, assert_interrupted
from tests.scenarios._run_soak import git as soak_git

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from ralph.config.models import AgentConfig

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(10)]

_KEPT = "refs/worktree/ralph-restored-work"
_HEADING = "## UNCOMMITTED WORK OF THIS RUN THAT CONFLICTED"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ("git", *args), cwd=root, check=True, capture_output=True, text=True
    ).stdout


def _commit(root: Path, name: str, text: str) -> None:
    (root / name).write_text(text, encoding="utf-8")
    _git(root, "add", name)
    _git(root, "commit", "--quiet", "-m", f"change {name}")


@pytest.fixture
def at_work(tmp_git_repo: Path) -> Path:
    root = tmp_git_repo
    _git(root, "branch", "-M", "main")
    _commit(root, "app.txt", "base\n")
    _git(root, "checkout", "--quiet", "-b", "feature")
    _commit(root, "policy.txt", "round\n")
    _git(root, "checkout", "--quiet", "main")
    _commit(root, "app.txt", "from another run\n")
    _git(root, "checkout", "--quiet", "feature")
    (root / "app.txt").write_text("development\n", encoding="utf-8")
    return root


def _land(root: Path, *, resolves: bool) -> None:
    def _agent(_config: AgentConfig, _prompt: str, **_options: object) -> Iterator[str]:
        (root / "app.txt").write_text("from another run\n", encoding="utf-8")
        return iter(("took the landed side",))

    config = UnifiedConfig.model_validate({"general": {}})
    bundle = cached_default_policy_bundle()
    context = make_display_context()
    deps = replace(
        make_test_pipeline_deps(context, policy_bundle=bundle),
        invoke_agent=_agent,
        recovery_controller=RecoveryController(),
    )
    scope = WorkspaceScope(root=str(root), allowed_roots=[str(root)])
    display = ParallelDisplay(context)
    landing = agent_round_landing(
        load_result=LoadResult(config, scope, None, bundle, "run"),
        display=display,
        display_context=context,
        pipeline_deps=deps if resolves else None,
    )
    landing(scope, config, frozenset({"app.txt"}))
    if resolves:
        return
    assert _git(root, "stash", "list") != ""
    loop = SimpleNamespace(
        hooks=RetryDiagnosticHooks(),
        policy_bundle=bundle,
        registry=AgentRegistry.from_config(config),
        active_display=display,
        display_context=context,
        config=config,
        workspace_scope=scope,
        pipeline_deps=deps,
        latest_state=[],
        controller=deps.recovery_controller,
    )
    assert run_owned_integration_conflict_resolution(loop, None)


def _prompt(root: Path, phase: str, drain: SessionDrain) -> str:
    policy = cached_default_policy_bundle()
    workspace = FsWorkspace(root)
    workspace.write("PROMPT.md", "Do the work")
    workspace.write(".agent/PLAN.md", "The plan")
    workspace.write(".agent/artifacts/plan.md", "The plan")
    return workspace.read(
        materialize_prompt_for_phase(
            PromptPhaseContext(
                phase=phase,
                workspace=workspace,
                pipeline_policy=policy.pipeline,
                session_caps=SessionCapabilities.defaults_for_drain(drain),
                workspace_root=root,
            ),
            PromptPhaseOptions(artifacts_policy=policy.artifacts),
        )
    )


@pytest.mark.parametrize("resolves", [True, False], ids=["while-landing", "in-development"])
def test_both_agents_can_read_the_version_that_a_resolution_left_out(
    at_work: Path, resolves: bool
) -> None:
    _land(at_work, resolves=resolves)

    assert _git(at_work, "stash", "list") == ""
    kept = _git(at_work, "for-each-ref", "--format=%(objectname)", "refs/worktree").strip()
    reference = f"{kept}:app.txt"
    assert _git(at_work, "show", reference) == "development\n"
    development = _prompt(at_work, "development", SessionDrain.DEVELOPMENT)
    analysis = _prompt(at_work, "development_analysis", SessionDrain.ANALYSIS)
    for prompt in (development, analysis):
        assert _HEADING in prompt
        assert f"`app.txt`: `{reference}`" in prompt
    assert "the work is not complete" in analysis.partition(_HEADING)[2]

    forget_resolved_work(at_work)

    assert _git(at_work, "for-each-ref", "refs/worktree") == ""
    assert _HEADING not in _prompt(at_work, "development", SessionDrain.DEVELOPMENT)


def _step(
    root: Path, monkeypatch: pytest.MonkeyPatch, phase: str, effect: object, event: object
) -> None:
    context = make_display_context()
    monkeypatch.setattr(checkpoint, "save", lambda *_a, **_k: None)
    monkeypatch.setattr(runner, "materialize_agent_prompt_if_needed", lambda *_a, **_k: None)
    for name in ("invoke_execute_effect_with_optional_display", "phase_event_after_agent_run"):
        monkeypatch.setattr(runner, name, lambda *_a, **_k: event)
    monkeypatch.setattr(runner, "call_determine_effect_from_policy", lambda *_a, **_k: effect)
    runner.run_pipeline_step(
        state=PipelineState(phase=phase),
        policy_bundle=cached_default_policy_bundle(),
        workspace_scope=WorkspaceScope(root),
        config=UnifiedConfig.model_validate({"general": {"auto_integrate_enabled": False}}),
        display=ParallelDisplay(context),
        display_context=context,
        verbosity=Verbosity.QUIET,
        registry=MagicMock(),
        pipeline_subscriber=None,
        pipeline_deps=make_test_pipeline_deps(display_context=context),
        _cycle_sample_box=[None],
        _development_sample_box=[None],
    )


def test_the_version_is_kept_until_an_analysis_accepts_the_work(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_git_repo
    remember_resolved_work(root, _git(root, "rev-parse", "HEAD").strip(), ("app.txt",))
    commit = CommitEffect(message_file="message")
    analysis = InvokeAgentEffect(agent_name="a", phase="development_analysis", prompt_file="a.md")
    skipped = ExhaustedAnalysisPhaseAdvanceEffect(phase="development_analysis")
    committed = PipelineEvent.COMMIT_SUCCESS
    sent_back = AnalysisDecisionEvent("development_analysis", "request_changes")
    planned = AnalysisDecisionEvent("planning_analysis", "completed")

    _step(
        root,
        monkeypatch,
        "development",
        replace(analysis, phase="development"),
        PipelineEvent.AGENT_SUCCESS,
    )
    _step(root, monkeypatch, "development_commit", commit, committed)
    _step(root, monkeypatch, "development_analysis", analysis, sent_back)
    _step(root, monkeypatch, "development_analysis", skipped, PipelineEvent.PHASE_ADVANCE)
    _step(root, monkeypatch, "development_final_commit", commit, committed)
    _step(root, monkeypatch, "planning_analysis", analysis, planned)
    invalidate_pipeline_state_if_prompt_changed(root)
    assert _HEADING in resolved_work_for_analysis(root, "")
    assert _git(root, "for-each-ref", "refs/worktree") != ""

    accepted = AnalysisDecisionEvent("development_analysis", "completed")
    _step(root, monkeypatch, "development_analysis", analysis, accepted)
    assert resolved_work_for_analysis(root, "") == ""
    assert _git(root, "for-each-ref", "refs/worktree") == ""


def test_only_ralphs_own_reference_is_removed(tmp_git_repo: Path) -> None:
    root = tmp_git_repo
    head = _git(root, "rev-parse", "HEAD").strip()
    mine = ("refs/worktree/mine", "refs/worktree/ralph-restored-work/mine", "refs/tags/mine")
    for name in mine:
        _git(root, "update-ref", name, head)
    remember_resolved_work(root, head, ("app.txt",))

    forget_resolved_work(root)

    kept = _git(root, "for-each-ref", "--format=%(refname)", "refs/worktree", "refs/tags")
    assert sorted(kept.split()) == sorted(mine)


def test_a_landing_without_a_conflict_leaves_no_note(at_work: Path) -> None:
    _git(at_work, "checkout", "--quiet", "--", "app.txt")
    (at_work / "new.txt").write_text("new\n", encoding="utf-8")

    _land(at_work, resolves=True)

    assert (at_work / "new.txt").read_text(encoding="utf-8") == "new\n"
    assert _HEADING not in _prompt(at_work, "development", SessionDrain.DEVELOPMENT)


def test_a_change_that_deletes_a_file_is_not_taken_for_a_kept_stash(at_work: Path) -> None:
    root = at_work
    (root / "app.txt").write_text("precious\n", encoding="utf-8")
    with development_work_set_aside(root):
        _commit(root, "app.txt", "landed\n")
    _git(root, "reset", "--quiet", "--hard")
    _commit(root, "other.txt", "one\n")
    _git(root, "checkout", "--quiet", "-b", "side")
    _git(root, "rm", "--quiet", "other.txt")
    _git(root, "commit", "--quiet", "-m", "delete other.txt")
    _git(root, "checkout", "--quiet", "feature")
    _commit(root, "other.txt", "two\n")
    subprocess.run(("git", "cherry-pick", "side"), cwd=root, check=False, capture_output=True)
    paths = tuple(unmerged_paths(root))

    assert paths == ("other.txt",)
    assert stash_behind_conflict(root, paths) == ""


def test_a_file_that_this_run_deleted_is_found_and_named(at_work: Path) -> None:
    (at_work / "app.txt").unlink()
    with development_work_set_aside(at_work):
        _commit(at_work, "app.txt", "landed\n")
    paths = tuple(unmerged_paths(at_work))
    saved = stash_behind_conflict(at_work, paths)

    assert saved == _git(at_work, "stash", "list", "--format=%H").strip()
    assert stage_paths(at_work, paths)
    finish_late_restore(at_work, saved, paths)
    assert _git(at_work, "stash", "list") == ""
    assert "`app.txt`: this run deleted it" in resolved_work_for_analysis(at_work, "")


def test_the_stash_stays_if_git_cannot_confirm_a_resolved_conflict(
    at_work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    really_run = development_set_aside.run_git

    def _run(args: Sequence[str], **options: object) -> object:
        if args[0] == "merge-tree":
            return GitRunResult(("git", *args), 129, "", "unknown option")
        return really_run(args, **options)

    def _resolve(root: Path) -> bool:
        (root / "app.txt").write_text("landed and developed\n", encoding="utf-8")
        return True

    monkeypatch.setattr(development_set_aside, "run_git", _run)
    with development_work_set_aside(at_work, _resolve):
        _commit(at_work, "app.txt", "landed\n")

    assert _git(at_work, "stash", "list") != ""


def test_a_long_list_of_files_is_cut(tmp_git_repo: Path) -> None:
    head = _git(tmp_git_repo, "rev-parse", "HEAD").strip()
    remember_resolved_work(tmp_git_repo, head, [f"file {number:02}" for number in range(60)])

    notice = resolved_work_for_analysis(tmp_git_repo, "")

    assert notice.count("- `file ") == 50
    assert "- and 10 more" in notice


def test_a_start_names_the_versions_that_nobody_compared(tmp_git_repo: Path) -> None:
    root = tmp_git_repo
    head = _git(root, "rev-parse", "HEAD").strip()
    shown: list[str] = []
    sink = logger.add(lambda message: shown.append(str(message)), level="WARNING")
    try:
        warn_of_work_left_in_a_stash(root)
        assert shown == []
        remember_resolved_work(root, head, ("app.txt",))
        warn_of_work_left_in_a_stash(root)
    finally:
        logger.remove(sink)

    assert len(shown) == 1
    assert head in shown[0]
    for command in shown[0].split("`")[1::2]:
        subprocess.run(shlex.split(command.replace("<id>", head)), check=True, capture_output=True)
    assert _git(root, "for-each-ref", "refs/worktree") == ""


@pytest.mark.timeout_seconds(30)
def test_a_stopped_and_resumed_run_still_shows_the_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[str] = []
    kept: list[str] = []

    def _resolved(soak: SoakRun, _call: AgentCall) -> None:
        head = soak_git(soak.root, "rev-parse", "HEAD")
        remember_resolved_work(soak.root, head, (WORK_FILE,))
        kept.append(f"{head}:{WORK_FILE}")

    def _develop(_soak: SoakRun, call: AgentCall) -> None:
        prompts.append(call.prompt)

    soak = SoakRun(
        tmp_path, monkeypatch, hooks={("planning", 1): _resolved, ("development", 1): _develop}
    )
    soak.seed()

    assert_interrupted(soak.run(interrupt_at=Interrupt("agent", "development")))
    resumed = soak.resume(cli=True, interrupt_at=Interrupt("agent", "development_commit_review"))

    assert "planning" not in resumed.phases, resumed.describe()
    assert len(kept) == 1
    assert _HEADING in prompts[-1]
    assert kept[0] in prompts[-1]
    reference = soak_git(soak.root, "for-each-ref", "--format=%(objectname)", _KEPT)
    assert kept[0] == f"{reference}:{WORK_FILE}"
