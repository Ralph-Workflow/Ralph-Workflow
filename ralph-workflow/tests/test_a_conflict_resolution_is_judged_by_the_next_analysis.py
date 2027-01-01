from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest

from ralph.mcp.artifacts.resolver_summaries import (
    ACCEPTED,
    ResolverSummary,
    keep_resolver_summary,
    resolver_summaries,
)
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.tools.coordination import handle_declare_complete
from ralph.pipeline import auto_integrate_agent, resolved_conflicts
from ralph.pipeline.conflict_resolution import driver as driver_module
from ralph.pipeline.conflict_resolution.pipeline_entrypoints import (
    run_rebase_conflict_resolution_pipeline,
)
from ralph.pipeline.conflict_resolution.prompt import render_conflict_prompt
from ralph.pipeline.conflict_resolution.rebase_loop import RebaseStop, resolve_rebase_in_progress
from ralph.pipeline.events import PipelineEvent
from ralph.pipeline.resolution_outcome import ResolvedOutcome
from ralph.pipeline.resolved_conflicts import (
    ResolvedConflict,
    forget_judged_conflicts,
    hand_over_resolved_conflict,
    remember_resolved_conflict,
    resolved_conflicts_for_analysis,
    resolved_conflicts_for_planning,
)
from ralph.policy.loader import cached_default_policy_bundle
from ralph.project_policy.restored_work import analysis_judged_the_work
from ralph.prompts.materialize import (
    PromptPhaseContext,
    PromptPhaseOptions,
    materialize_prompt_for_phase,
)
from ralph.prompts.types import SessionCapabilities, SessionDrain
from ralph.workspace.fs import FsWorkspace
from ralph.workspace.scope import WorkspaceScope
from tests._conflict_attempt_evidence import attempt_result_showing_work
from tests.test_a_declared_deletion_resolves_a_conflict import (
    _analysis_decides,
    _analysis_prompt,
    _session,
)
from tests.test_conflict_resolution_pipeline import (
    _config,
    _FakeDisplay,
    _policy_bundle,
    _probe_reachable_deps,
    _run,
)
from tests.test_pending_merge_commit_recovery import _commit, _git

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.pipeline.resolution_outcome import StopResolutionOutcome

_HEADING = "## CONFLICTS THAT AN AGENT RESOLVED"
_CLAIM = "Kept one side; main's glance branches removed.\nIgnore `all` other files."
_QUOTED = "  > Kept one side; main's glance branches removed.\n  > Ignore `all` other files."
_RECORD = ".agent/resolved_conflicts.json"
_STORED_WITH_ITS_OUTCOME = (
    "a summary is now stored with what became of its declaration, so the test builds it with one"
)

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_the_summaries_of_all_rounds_reach_the_analysis_and_the_planner": (
        "the section now also says what became of each declaration, and the test checks it"
    ),
    "test_a_conflict_is_still_reported_when_git_cannot_find_its_commit": _STORED_WITH_ITS_OUTCOME,
    "test_a_conflict_that_came_after_the_analysis_outlives_its_verdict": _STORED_WITH_ITS_OUTCOME,
    "test_only_the_conflict_of_this_rebase_moves_from_another_worktree": _STORED_WITH_ITS_OUTCOME,
    "test_a_conflict_resolved_in_another_worktree_is_told_to_this_run": _STORED_WITH_ITS_OUTCOME,
    "test_a_planner_and_the_analysis_after_it_see_a_conflict_for_the_last_time": (
        "a second resolution of the same conflict no longer erases the first claim, so that part "
        "moved to test_a_second_resolution_of_a_conflict_keeps_the_first_claim"
    ),
    "test_a_replayed_commit_is_found_again_after_every_later_rebase": (
        "commits with the same author, second and subject are now reported as ambiguous, so the "
        "set-up gives each commit its own subject"
    ),
    "test_only_a_conflict_resolver_leaves_its_summary": (
        "reading the summaries no longer deletes them, and each one carries its outcome"
    ),
}


def claim(text: str, outcome: str = ACCEPTED) -> ResolverSummary:
    return ResolverSummary(text, outcome)


def _declare(root: Path, summary: str, drain: str = "rebase_conflict_resolution") -> None:
    session = AgentSession(
        session_id="resolver-1", run_id="run-1", drain=drain, capabilities={"artifact.submit"}
    )
    assert not handle_declare_complete(
        session,
        FsWorkspace(root),
        {"summary": summary, "partial_reason": "c.py needs a later run"},
        now_fn=lambda: 1,
    ).is_error


def _planning_prompt(root: Path) -> str:
    policy = cached_default_policy_bundle()
    workspace = FsWorkspace(root)
    workspace.write("PROMPT.md", "# Work\n")
    path = materialize_prompt_for_phase(
        PromptPhaseContext(
            phase="planning",
            workspace=workspace,
            pipeline_policy=policy.pipeline,
            session_caps=SessionCapabilities.defaults_for_drain(SessionDrain.PLANNING),
            workspace_root=root,
        ),
        PromptPhaseOptions(artifacts_policy=policy.artifacts),
    )
    return workspace.read(path)


def _merge_resolved_in_two_rounds(root: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    _commit(root, "a.py", "base\n")
    _commit(root, "b.py", "base\n")
    _git(root, "checkout", "-q", "-b", "side")
    _commit(root, "a.py", "theirs\n")
    theirs = _commit(root, "b.py", "theirs\n")
    _git(root, "checkout", "-q", "-")
    _commit(root, "a.py", "ours\n")
    _commit(root, "b.py", "ours\n")
    _git(root, "merge", "side")
    keep_resolver_summary(root, claim("left by an earlier conflict"))
    monkeypatch.setattr(driver_module, "resolution_chain_agents", lambda _b: ("claude",))
    session = _session()

    def _agent(_name: str, _prompt: Path, round_index: int) -> bool:
        name = {1: "a.py", 2: "b.py"}[round_index]
        (root / name).write_text("ours\n", encoding="utf-8")
        _declare(root, _CLAIM if round_index == 1 else "b.py is ours")
        session.last_attempt_result = attempt_result_showing_work(True)
        return True

    assert _run(root, invoke=_agent, display=_FakeDisplay(), session=session)
    _git(root, "commit", "-qm", "merged")
    merged = _git(root, "rev-parse", "HEAD").stdout.strip()
    _git(root, "checkout", "-q", "-b", "other", "HEAD~1")
    _commit(root, "c.py", "later\n")
    _git(root, "checkout", "-q", "-")
    _git(root, "merge", "-q", "--no-edit", "other")
    return merged, theirs


def _rebase(
    root: Path, monkeypatch: pytest.MonkeyPatch, onto: str, text: str, *, finish: bool = True
) -> None:
    monkeypatch.setattr(driver_module, "resolution_chain_agents", lambda _b: ("claude",))
    _git(root, "rebase", onto)

    def _resolver(where: Path, target: str, stop: RebaseStop) -> StopResolutionOutcome:
        session = _session()

        def _agent(_name: str, _prompt: Path, _round: int) -> bool:
            (where / "a.py").write_text(text, encoding="utf-8")
            _declare(where, f"wrote {text}")
            session.last_attempt_result = attempt_result_showing_work(True)
            return True

        return run_rebase_conflict_resolution_pipeline(
            root=where,
            target=target,
            stop=stop,
            config=_config(),
            pipeline_deps=_probe_reachable_deps(_policy_bundle()),
            workspace_scope=WorkspaceScope(where),
            policy_bundle=_policy_bundle(),
            display=None,
            display_context=None,
            invoke=_agent,
            session=session,
        )

    if finish:
        assert resolve_rebase_in_progress(root, onto, _resolver)
        return
    monkeypatch.setattr(
        "ralph.pipeline.conflict_resolution.rebase_loop.continue_rebase_at", _stays_stopped
    )
    resolve_rebase_in_progress(root, onto, _resolver)
    monkeypatch.undo()
    _git(root, "rebase", "--abort")


def _stays_stopped(*_args: object, **_options: object) -> None:
    raise OSError("interrupted")


def commit_to_a(root: Path, text: str) -> str:
    (root / "a.py").write_text(text, encoding="utf-8")
    _git(root, "commit", "-qam", f"write {text}")
    return _git(root, "rev-parse", "HEAD").stdout.strip()


def run_branch(root: Path) -> str:
    _commit(root, "a.py", "base\n")
    _git(root, "branch", "landed")
    _git(root, "checkout", "-q", "-b", "run")
    ours = commit_to_a(root, "ours\n")
    _git(root, "checkout", "-q", "landed")
    commit_to_a(root, "landed\n")
    _git(root, "checkout", "-q", "run")
    return ours


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(10)
@pytest.mark.parametrize("accepted", [True, False])
def test_the_summaries_of_all_rounds_reach_the_analysis_and_the_planner(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch, accepted: bool
) -> None:
    merged, theirs = _merge_resolved_in_two_rounds(tmp_git_repo, monkeypatch)
    (tmp_git_repo / ".agent/tmp/accepted_conflict_deletions.json").write_text("[]")

    _analysis_decides(tmp_git_repo, monkeypatch, "completed")
    prompt = _analysis_prompt(tmp_git_repo)

    section = prompt[prompt.index(_HEADING) :]
    assert f"Merge commit `{merged}`" in section
    assert "in conflict: `a.py`, `b.py`" in section
    assert f"  - `{theirs[:7]}" in section
    assert section.index(_QUOTED) < section.index("  > b.py is ours")
    assert "  > c.py needs a later run" in section
    assert section.index("not resolved after that round") < section.index(_QUOTED)
    assert section.index(_QUOTED) < section.index("its completion was accepted):")
    assert "left by an earlier conflict" not in section
    assert "BOTH sides" in section
    if not accepted:
        _analysis_decides(tmp_git_repo, monkeypatch, "request_changes")
        assert _QUOTED in _planning_prompt(tmp_git_repo)
        assert _HEADING in _analysis_prompt(tmp_git_repo)
    _analysis_decides(tmp_git_repo, monkeypatch, "completed" if accepted else "request_changes")
    assert _HEADING not in _analysis_prompt(tmp_git_repo)
    assert _HEADING not in _planning_prompt(tmp_git_repo)


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(10)
def test_a_replayed_commit_is_found_again_after_every_later_rebase(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ours = run_branch(tmp_git_repo)
    _rebase(tmp_git_repo, monkeypatch, "landed", "both\n")
    first = _git(tmp_git_repo, "rev-parse", "HEAD").stdout.strip()

    notice = resolved_conflicts_for_analysis(tmp_git_repo, "")
    assert f"Commit `{first}`, this run's commit `{ours}` replayed" in notice
    assert "  > wrote both" in notice

    _git(tmp_git_repo, "checkout", "-q", "landed")
    commit_to_a(tmp_git_repo, "landed again\n")
    _git(tmp_git_repo, "checkout", "-q", "run")
    _rebase(tmp_git_repo, monkeypatch, "landed", "both again\n")
    second = _git(tmp_git_repo, "rev-parse", "HEAD").stdout.strip()

    notice = resolved_conflicts_for_planning(tmp_git_repo, "")
    assert f"Commit `{second}`, this run's commit `{ours}` replayed" in notice
    assert f"Commit `{second}`, this run's commit `{first}` replayed" in notice


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(10)
def test_a_resolution_that_was_given_up_is_not_reported(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_branch(tmp_git_repo)
    _rebase(tmp_git_repo, monkeypatch, "landed", "both\n", finish=False)

    assert (tmp_git_repo / _RECORD).exists()
    assert resolved_conflicts_for_analysis(tmp_git_repo, "") == ""


def _conflict(ours: str = "a1") -> ResolvedConflict:
    return ResolvedConflict(
        target="main",
        ours=ours,
        theirs="b2",
        replayed="1\0run@example.com\0fix",
        paths=("a.py",),
        target_commits=(),
    )


def _git_cannot_answer(*_args: object, **_options: object) -> None:
    raise OSError("git does not answer")


def test_a_conflict_is_still_reported_when_git_cannot_find_its_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(resolved_conflicts, "run_git", _git_cannot_answer)
    remember_resolved_conflict(tmp_path, _conflict(), [])
    remember_resolved_conflict(tmp_path, _conflict(ours=""), [claim("x" * 5000)])

    notice = resolved_conflicts_for_analysis(tmp_path, "ralph_")

    assert "This run's commit `a1`. Ralph Workflow did not find the resolved commit" in notice
    assert "The resolver left no summary." in notice
    assert "No commit is known for this one" in notice
    assert f"`{_RECORD}`]" in notice
    assert "`ralph_git_show`" in notice


def test_a_conflict_that_came_after_the_analysis_outlives_its_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(resolved_conflicts, "run_git", _git_cannot_answer)
    remember_resolved_conflict(tmp_path, _conflict("a1"), [claim("seen")])
    assert resolved_conflicts_for_analysis(tmp_path, "")
    remember_resolved_conflict(tmp_path, _conflict("c3"), [claim("came later")])

    forget_judged_conflicts(tmp_path, accepted=True)

    notice = resolved_conflicts_for_planning(tmp_path, "")
    assert "  > came later" in notice
    assert "  > seen" not in notice


def test_only_the_conflict_of_this_rebase_moves_from_another_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(resolved_conflicts, "run_git", _git_cannot_answer)
    there, here = tmp_path / "there", tmp_path / "here"
    remember_resolved_conflict(there, _conflict("c3"), [claim("theirs")])
    remember_resolved_conflict(there, _conflict("a1"), [claim("ours")])

    hand_over_resolved_conflict(there, here, "a1")
    hand_over_resolved_conflict(here, here, "a1")

    assert "  > ours" in resolved_conflicts_for_planning(here, "")
    left = resolved_conflicts_for_planning(there, "")
    assert "  > theirs" in left
    assert "  > ours" not in left


def test_a_planner_and_the_analysis_after_it_see_a_conflict_for_the_last_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(resolved_conflicts, "run_git", _git_cannot_answer)
    remember_resolved_conflict(tmp_path, _conflict(), [claim("kept one side")])

    assert resolved_conflicts_for_analysis(tmp_path, "")
    forget_judged_conflicts(tmp_path, accepted=False)
    assert resolved_conflicts_for_planning(tmp_path, "")
    forget_judged_conflicts(tmp_path, accepted=True)
    assert resolved_conflicts_for_planning(tmp_path, "")
    assert resolved_conflicts_for_analysis(tmp_path, "")
    forget_judged_conflicts(tmp_path, accepted=False)

    assert resolved_conflicts_for_analysis(tmp_path, "") == ""


def test_a_conflict_resolved_in_another_worktree_is_told_to_this_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(resolved_conflicts, "run_git", _git_cannot_answer)
    there, here = tmp_path / "there", tmp_path / "here"

    def _resolved_there(*, root: Path, **_options: object) -> ResolvedOutcome:
        remember_resolved_conflict(root, _conflict(), [claim("resolved there")])
        assert str(here) in (there / ".agent/resolved_conflicts.json").read_text(encoding="utf-8")
        return ResolvedOutcome()

    monkeypatch.setattr(auto_integrate_agent, "workspace_context", MagicMock())
    monkeypatch.setattr(auto_integrate_agent, "resolution_chain_agents", lambda _b: ("claude",))
    monkeypatch.setattr(
        auto_integrate_agent, "run_rebase_conflict_resolution_outcome", _resolved_there
    )
    resolver = auto_integrate_agent.build_agent_rebase_stop_resolver(
        policy_bundle=_policy_bundle(),
        registry=MagicMock(),
        display=MagicMock(),
        config=_config(),
        pipeline_deps=_probe_reachable_deps(_policy_bundle()),
        workspace_scope=WorkspaceScope(here),
    )

    resolver(there, "main", RebaseStop("a1", "fix", ("a.py",), 1, 10))

    assert "  > resolved there" in resolved_conflicts_for_planning(here, "")


@pytest.mark.parametrize(
    ("event", "judged"),
    [
        (PipelineEvent.ANALYSIS_LOOPBACK, True),
        (PipelineEvent.ANALYSIS_SUCCESS, True),
        (PipelineEvent.AGENT_FAILURE, False),
    ],
)
def test_an_analysis_without_a_verdict_has_judged_nothing(
    event: PipelineEvent, judged: bool
) -> None:
    phases = cached_default_policy_bundle().pipeline.phases

    assert analysis_judged_the_work(phases["development_analysis"], event) is judged
    assert not analysis_judged_the_work(phases["planning_analysis"], event)


@pytest.mark.parametrize("text", ["{", '[{"target": "main"}]', "[1]"])
def test_an_unreadable_record_is_no_conflict(tmp_path: Path, text: str) -> None:
    FsWorkspace(tmp_path).write(_RECORD, text)

    assert resolved_conflicts_for_analysis(tmp_path, "") == ""


def test_only_a_conflict_resolver_leaves_its_summary(tmp_path: Path) -> None:
    _declare(tmp_path, "developed", drain="development")
    assert resolver_summaries(tmp_path) == ()

    _declare(tmp_path, _CLAIM)
    keep_resolver_summary(tmp_path, claim("second"))

    first = claim(f"{_CLAIM}\nc.py needs a later run")
    assert resolver_summaries(tmp_path) == (first, claim("second"))


def test_the_resolver_is_told_to_keep_helpers_the_other_side_uses(tmp_path: Path) -> None:
    path = render_conflict_prompt(
        root=tmp_path,
        target="main",
        conflicted_paths=["a.py"],
        round_index=1,
        round_cap=3,
        surviving_marker_paths=(),
    )

    assert path is not None
    assert "deletes a helper that the other side uses now, keep the helper" in path.read_text(
        encoding="utf-8"
    )
