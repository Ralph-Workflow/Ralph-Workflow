from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest

from ralph.config.models import AgentConfig, UnifiedConfig
from ralph.git import proposal_seal
from ralph.git.commit_result import CommitCreationResult, CommitCreationStatus
from ralph.pipeline.commit_executor import execute_commit_effect
from ralph.pipeline.effects import CommitEffect, InvokeAgentEffect
from ralph.pipeline.phase_agent_handler import phase_event_after_agent_run
from ralph.pipeline.phase_entry_cleaner import clear_phase_entry_drains
from ralph.pipeline.prompt_prep import materialize_agent_prompt_if_needed
from ralph.pipeline.runner import execute_pending_rollback
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import load_policy
from ralph.prompts import last_cycle
from ralph.prompts.last_cycle import (
    LAST_CYCLE_PATH,
    LAST_CYCLE_RECORD_PATH,
    last_cycle_note,
    record_cut_round,
    record_development_commit,
    record_round_started,
    round_is_open,
    round_was_cut,
)
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from ralph.policy.models import PolicyBundle

_RUN = "run-1"
_REVIEWED = "6" * 40
_FIRST_FIX = "a" * 40
_SECOND_FIX = "4" * 40
_VERDICT_PATH = ".agent/artifacts/development_analysis_decision.md"
_FINDING = "The fusion counts observations that are not eligible."
_RESULT_PATH = ".agent/artifacts/development_result.md"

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


def _verdict(status: str) -> str:
    fixes = "" if status == "completed" else f"## How To Fix\n- [FIX-1] {_FINDING}\n"
    return (
        f"---\ntype: development_analysis_decision\nstatus: {status}\n---\n"
        f"## Summary\n- [SUM-1] Verdict {status}.\n{fixes}"
    )


def _result(status: str, summary: str) -> str:
    return (
        f"---\ntype: development_result\nstatus: {status}\n---\n## Summary\n"
        f"- [SUM-1] {summary}\n## Files Changed\n- [FC-1] src/a.py\n"
        "## Next Steps\n- [NEXT-1] Build the rest.\n"
    )


@lru_cache(maxsize=1)
def _bundle() -> PolicyBundle:
    return load_policy(Path(__file__).resolve().parents[2] / "ralph" / "policy" / "defaults")


class _Project:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.workspace = FsWorkspace(root)
        self.workspace.write("PROMPT.md", "Do the work")
        self.commits: list[tuple[str, str]] = [(_REVIEWED, "feat: first part")]
        self.asked: list[str] = []

    @property
    def head(self) -> str:
        return self.commits[-1][0]

    def commits_since(self, _root: Path, commit: str) -> list[str] | None:
        self.asked.append(commit)
        known = [sha for sha, _subject in self.commits]
        if commit not in known:
            return None
        return [
            f"{sha} {subject}" for sha, subject in reversed(self.commits[known.index(commit) + 1 :])
        ]

    def enter(self, phase: str, previous: str) -> None:
        bundle = _bundle()
        clear_phase_entry_drains(self.workspace, phase, previous, bundle.pipeline, bundle.artifacts)

    def _accept(self, phase: str, run: str) -> None:
        registry_config = UnifiedConfig(agents={"dev": AgentConfig(cmd="opencode")})
        phase_event_after_agent_run(
            effect=InvokeAgentEffect(agent_name="dev", phase=phase, prompt_file="PROMPT.md"),
            config=registry_config,
            policy_bundle=_bundle(),
            workspace=self.workspace,
            display=MagicMock(),
            state=PipelineState(phase=phase, run_id=run),
        )

    def analyse(self, status: str, *, run: str = _RUN) -> None:
        self.enter("development_analysis", "development_commit")
        self.workspace.write(_VERDICT_PATH, _verdict(status))
        self._accept("development_analysis", run)

    def develop(self, status: str, summary: str, *, run: str = _RUN) -> None:
        self.enter("development", "development_analysis")
        self.workspace.write(".agent/artifacts/plan.md", _PLAN)
        self.workspace.write(_RESULT_PATH, _result(status, summary))
        self._accept("development", run)

    def commit(self, sha: str, subject: str, *, phase: str = "development_commit") -> None:
        self.enter(phase, "development_commit_review")
        record_development_commit(self.workspace, sha, f"{subject}\n\nBody.")
        self.commits.append((sha, subject))

    def cut_round(self, *, run: str = _RUN) -> None:
        self.enter("development", "development_analysis")
        record_cut_round(self.workspace, run=run)

    def roll_back(self) -> None:
        execute_pending_rollback(
            PipelineState(
                phase="development",
                rollback_ref="refs/ralph/proposals/run/1",
                rollback_pending=True,
            ),
            self.root,
            _bundle().pipeline,
            checkpoint_path=self.root / "rollback.json",
        )

    def commit_like_a_run(self, sha: str, subject: str, *, work: bool = True) -> None:
        self.enter("development_commit", "development_commit_review")
        message = self.root / ".agent" / "artifacts" / "commit_message.md"
        message.parent.mkdir(parents=True, exist_ok=True)
        message.write_text(f"---\ntype: commit\nsubject: {subject}\n---\n", encoding="utf-8")
        execute_commit_effect(
            CommitEffect(message_file=str(message)),
            self.root,
            create_commit_fn=lambda *_args, **_kwargs: CommitCreationResult(
                CommitCreationStatus.CREATED, sha=sha
            ),
            stage_all_fn=lambda *_args, **_kwargs: None,
            has_commit_work_fn=lambda _root: work,
            render_commit_message_fn=lambda *_args: None,
            has_residual_work_fn=lambda _root: False,
        )
        self.commits.append((sha, subject))

    def prompt(
        self,
        *,
        run: str = _RUN,
        phase: str = "planning",
        previous: str | None = "x",
        saved: int = 0,
    ) -> str:
        if previous is not None:
            self.enter(phase, previous)
        registry = MagicMock()
        registry.get.return_value = AgentConfig(cmd="opencode")
        materialize_agent_prompt_if_needed(
            InvokeAgentEffect(agent_name="planner", phase=phase, prompt_file="PROMPT.md"),
            PipelineState(
                phase=phase, previous_phase=previous, run_id=run, checkpoint_saved_count=saved
            ),
            self.workspace,
            _bundle(),
            registry,
        )
        return self.workspace.read(f".agent/tmp/{phase}_prompt.md")

    def plan_analysis_prompt(self, *, run: str = _RUN) -> str:
        self.enter("planning_analysis", "planning")
        self.workspace.write(".agent/PLAN.md", _PLAN)
        return self.prompt(run=run, phase="planning_analysis", previous=None)

    def new_cycle(self) -> str:
        return self.prompt(previous="development_final_commit")

    def handover(self) -> str:
        return self.workspace.read(LAST_CYCLE_PATH)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Project:
    created = _Project(tmp_path)
    for module in ("phases.execution", "phases.analysis", "pipeline.commit_executor"):
        monkeypatch.setattr(f"ralph.{module}.get_head_sha", lambda _root: created.head)
    for note in (last_cycle.last_cycle_note, last_cycle.cut_round_note_for_the_plan_analysis):
        monkeypatch.setitem(note.__kwdefaults__, "commits_since", created.commits_since)
    return created


def _failed_then_fixed_without_an_analysis(project: _Project) -> None:
    project.analyse("failed")
    project.develop("partial", "Fixed the fusion.")
    project.commit(_FIRST_FIX, "fix: count eligible observations")
    project.commit(_SECOND_FIX, "fix: the prior", phase="development_final_commit")


def test_a_failed_verdict_and_the_unchecked_fixes_reach_the_next_planning(
    project: _Project,
) -> None:
    project.develop("partial", "Built the first half.")
    project.analyse("failed")
    project.develop("partial", "Fixed the fusion.")
    project.commit_like_a_run(_FIRST_FIX, "fix: count eligible observations")
    project.commit(_SECOND_FIX, "fix: the prior", phase="development_final_commit")

    prompt = project.new_cycle()
    handover = project.handover()

    assert project.workspace.absolute_path(LAST_CYCLE_PATH) in prompt
    assert (
        "No analysis since `666666666666`: this run's commit phase made 2 commits after it."
        in prompt
    )
    assert "hints from an earlier cycle: check each against the current tree" in prompt
    assert "To check means to read the current code and the last results" in prompt
    assert (
        "do not start that run now: make it the first step of the work unit that depends on it"
        in prompt
    )
    assert "The request comes first." in prompt
    assert _FINDING not in prompt
    assert "Fixed the fusion." not in prompt
    assert not project.workspace.exists(_VERDICT_PATH)
    assert "not the current verdict" in handover
    assert "Last analysis verdict: `failed`, at commit `666666666666`" in handover
    assert _FINDING in handover
    assert "Last development result: `partial`" in handover
    assert "Fixed the fusion." in handover
    assert "Ralph then committed `aaaaaaaaaaaa`. No analysis has seen it." in handover
    assert "- `aaaaaaaaaaaa` fix: count eligible observations" in handover
    assert "- `444444444444` fix: the prior" in handover


_CUT = "ended at Ralph's time limit without a result"
_BUILD_FIRST = "Make building the project the first work unit of the plan, as a unit of its own"


def test_a_commit_of_a_cut_round_makes_the_build_the_first_work_unit(project: _Project) -> None:
    project.develop("completed", "Built the first half.")
    project.commit_like_a_run(_FIRST_FIX, "feat: first half")
    project.analyse("failed")
    project.cut_round()
    project.commit_like_a_run(_SECOND_FIX, "fix: the fitting")

    prompt = project.new_cycle()
    handover = project.handover()

    for text in (prompt, handover):
        assert f"Commit `444444444444` comes from a development round that {_CUT}" in text
        assert "The code may not build" in text
        assert _BUILD_FIRST in text
    assert (
        "## Development result of an earlier round, before the round that was cut off: `completed`"
        in handover
    )
    assert "Last development result" not in handover


@pytest.mark.parametrize("status", ["completed", "partial"])
def test_an_accepted_result_ends_the_round(project: _Project, status: str) -> None:
    record_round_started(project.workspace, run=_RUN)
    assert round_is_open(project.workspace, run=_RUN)

    project.develop(status, "Fixed the fusion.")

    assert not round_is_open(project.workspace, run=_RUN)


_REPAIRED = "a later commit on this branch has already repaired it"


def _planned_after_a_cut_round(project: _Project) -> None:
    project.analyse("failed")
    project.cut_round()
    project.commit(_FIRST_FIX, "fix: the fitting")
    project.new_cycle()


def test_the_planner_plans_no_repair_that_has_already_landed(project: _Project) -> None:
    _planned_after_a_cut_round(project)

    for text in (project.new_cycle(), project.handover()):
        assert f"If {_REPAIRED}, plan no second repair" in text
        assert "a commit message alone is no evidence" in text


def test_the_analysis_of_the_plan_is_told_about_the_cut_round(project: _Project) -> None:
    _planned_after_a_cut_round(project)
    project.commits[-1] = ("c" * 40, "fix: the fitting")

    prompt = project.plan_analysis_prompt()

    assert f"Commit `cccccccccccc` comes from a development round that {_CUT}" in prompt
    assert "The code may not build" in prompt
    assert f"or evidence that {_REPAIRED}" in prompt
    assert "a commit message alone is no evidence" in prompt
    assert "What the last analysis and development reported" not in prompt


@pytest.mark.parametrize("run", [_RUN, "run-2"])
def test_the_analysis_of_a_plan_hears_nothing_without_a_cut_round_of_this_run(
    project: _Project, run: str
) -> None:
    if run == _RUN:
        _failed_then_fixed_without_an_analysis(project)
        project.new_cycle()
    else:
        _planned_after_a_cut_round(project)

    assert _CUT not in project.plan_analysis_prompt(run=run)


def test_the_commit_of_a_cut_round_is_not_said_to_belong_to_the_older_result(
    project: _Project,
) -> None:
    project.develop("completed", "Built the first half.")
    project.cut_round()
    project.commit(_FIRST_FIX, "fix: the fitting")

    project.new_cycle()

    assert "Ralph then committed" not in project.handover()
    assert "The next development round was cut off before Ralph committed this one" in (
        project.handover()
    )


def test_the_cut_commit_is_named_by_its_id_after_a_rebase(project: _Project) -> None:
    project.analyse("failed")
    project.cut_round()
    project.commit(_FIRST_FIX, "fix: the fitting")
    project.commits[-1] = ("c" * 40, "fix: the fitting")

    assert f"Commit `cccccccccccc` comes from a development round that {_CUT}" in (
        project.new_cycle()
    )


def test_every_commit_of_a_cut_round_is_named(project: _Project) -> None:
    project.cut_round()
    project.commit(_FIRST_FIX, "fix: one part")
    project.commit(_SECOND_FIX, "fix: the other part", phase="development_final_commit")

    assert "Commits `444444444444`, `aaaaaaaaaaaa` come from a development round" in (
        project.new_cycle()
    )


def test_cut_work_that_was_not_committed_is_named_too(project: _Project) -> None:
    project.analyse("completed")
    project.cut_round()

    prompt = project.new_cycle()

    assert f"The uncommitted work in this tree comes from a development round that {_CUT}" in prompt
    assert "The last analysis passed" not in prompt


def test_a_result_after_the_cut_round_is_the_last_result(project: _Project) -> None:
    project.cut_round()
    project.commit_like_a_run(_FIRST_FIX, "fix: the fitting")
    project.develop("partial", "Went on.")

    assert _BUILD_FIRST in project.new_cycle()
    assert "## Last development result: `partial`" in project.handover()


def test_an_analysis_after_the_cut_round_settles_it(project: _Project) -> None:
    project.cut_round()
    project.commit(_FIRST_FIX, "fix: the fitting")
    project.analyse("failed")
    project.commit(_SECOND_FIX, "fix: findings")

    assert _CUT not in project.new_cycle()
    assert _CUT not in project.handover()


def test_a_commit_after_the_cut_work_was_committed_is_not_called_cut(project: _Project) -> None:
    project.cut_round()
    assert round_was_cut(project.workspace)
    project.commit_like_a_run(_FIRST_FIX, "fix: the fitting")
    assert not round_was_cut(project.workspace)
    project.commit_like_a_run(_SECOND_FIX, "docs: other")

    assert f"Commit `aaaaaaaaaaaa` comes from a development round that {_CUT}" in (
        project.new_cycle()
    )


def test_cut_work_that_was_rolled_back_is_not_named(
    project: _Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(proposal_seal, "rollback", lambda *_args, **_kwargs: None)
    project.cut_round()

    project.roll_back()

    assert not round_was_cut(project.workspace)


def test_a_cut_round_that_left_no_changes_is_not_named(project: _Project) -> None:
    project.cut_round()

    project.commit_like_a_run(_FIRST_FIX, "fix: nothing", work=False)

    assert not round_was_cut(project.workspace)


def test_a_record_of_an_older_version_is_still_read(project: _Project) -> None:
    _failed_then_fixed_without_an_analysis(project)
    record = json.loads(project.workspace.read(LAST_CYCLE_RECORD_PATH))
    del record["cut_commits"], record["cut_pending"], record["result"]["before_cut"]
    project.workspace.write(LAST_CYCLE_RECORD_PATH, json.dumps(record))

    assert "No analysis since `666666666666`" in project.new_cycle()


def test_a_passed_analysis_with_nothing_after_it_says_only_that(project: _Project) -> None:
    project.develop("completed", "Built all of it.")
    project.analyse("completed")

    prompt = project.new_cycle()

    said = "The last analysis passed at commit `666666666666`, and this run's commit phase made no commit after it."
    assert said in prompt
    assert "hints from an earlier cycle" not in prompt
    assert project.handover() == f"# Hand-over from an earlier cycle\n\n{said}\n"


def test_a_passed_analysis_does_not_cover_later_commits(project: _Project) -> None:
    project.develop("completed", "Built all of it.")
    project.analyse("completed")
    project.commit(_FIRST_FIX, "chore: rest", phase="development_final_commit")

    prompt = project.new_cycle()

    assert (
        "No analysis since `666666666666`: this run's commit phase made 1 commit after it."
        in prompt
    )
    assert "The last analysis passed" not in prompt


def test_a_result_after_a_passed_analysis_is_not_called_checked(project: _Project) -> None:
    project.analyse("completed")
    project.develop("partial", "Started more.")

    prompt = project.new_cycle()

    assert "The last analysis passed" not in prompt
    assert "Started more." in project.handover()
    assert "Ralph made no commit after it. No analysis has seen it." in project.handover()


def test_an_unreadable_verdict_does_not_stop_the_phase(
    project: _Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_workspace: object, _type: str, _path: str) -> str:
        raise OSError("disk error")

    monkeypatch.setattr(last_cycle, "submitted_markdown", refuse)
    project.analyse("failed")

    assert "The last analysis checked commit `666666666666`" in project.new_cycle()
    assert "Ralph could not read its text." in project.handover()


def test_the_first_cycle_has_no_hand_over(project: _Project) -> None:
    assert "The last cycle" not in project.new_cycle()
    assert not project.workspace.exists(LAST_CYCLE_PATH)


def test_a_cycle_without_any_analysis_says_so(project: _Project) -> None:
    project.develop("partial", "Built half.")
    project.commit(_FIRST_FIX, "feat: half")

    assert "Ralph has no analysis verdict for this work." in project.new_cycle()
    assert "Last analysis verdict" not in project.handover()
    assert project.asked == []


def test_a_new_cycle_replaces_the_hand_over(project: _Project) -> None:
    _failed_then_fixed_without_an_analysis(project)
    project.new_cycle()
    project.develop("completed", "Finished it.")
    project.analyse("completed")
    project.new_cycle()

    assert _FINDING not in project.handover()
    leftovers = [path.name for path in (project.root / ".agent/tmp").glob("last_cycle*")]
    assert sorted(leftovers) == ["last_cycle.json", "last_cycle.md"]


def test_another_run_or_request_gets_no_hand_over(project: _Project) -> None:
    _failed_then_fixed_without_an_analysis(project)
    project.new_cycle()

    assert "The last cycle" not in project.prompt(run="run-2", previous="x")
    assert not project.workspace.exists(LAST_CYCLE_PATH)
    assert "The last cycle" in project.new_cycle()
    project.workspace.write("PROMPT.md", "Do something else")
    assert "The last cycle" not in project.new_cycle()
    assert not project.workspace.exists(LAST_CYCLE_PATH)


def test_a_new_run_does_not_inherit_the_other_half(project: _Project) -> None:
    project.analyse("failed")
    project.develop("partial", "Work of the second run.", run="run-2")

    project.prompt(run="run-2", previous="x")

    assert _FINDING not in project.handover()
    assert "Work of the second run." in project.handover()


def test_a_resumed_planning_keeps_the_hand_over(project: _Project) -> None:
    _failed_then_fixed_without_an_analysis(project)
    project.new_cycle()

    resumed = project.prompt(previous=None, saved=1)

    assert "No analysis since `666666666666`: this run's commit phase made 2 commits" in resumed
    assert _FINDING in project.handover()


def test_a_damaged_record_claims_nothing(project: _Project) -> None:
    _failed_then_fixed_without_an_analysis(project)
    project.new_cycle()

    for damaged in ("", "{", "[]", '{"task": ["run-1", ""]}', '{"task": 1, "verdict": 2}'):
        project.workspace.write(LAST_CYCLE_RECORD_PATH, damaged)
        assert last_cycle_note(project.workspace, run=_RUN) == ""
        assert not project.workspace.exists(LAST_CYCLE_PATH)

    project.develop("partial", "Went on.")
    project.new_cycle()
    assert "Went on." in project.handover()


def test_a_missing_record_claims_nothing(project: _Project) -> None:
    _failed_then_fixed_without_an_analysis(project)
    project.workspace.remove(LAST_CYCLE_RECORD_PATH)

    assert "The last cycle" not in project.new_cycle()


def test_unreadable_history_is_admitted(project: _Project) -> None:
    _failed_then_fixed_without_an_analysis(project)
    project.commits = [("9" * 40, "chore: rewritten")]

    prompt = project.new_cycle()

    assert "this run's commit phase made 2 commits after it. Ralph could not compare" in prompt
    assert "- `aaaaaaaaaaaa` fix: count eligible observations" in project.handover()


def test_commits_of_other_runs_are_not_this_runs_unchecked_work(project: _Project) -> None:
    _failed_then_fixed_without_an_analysis(project)
    project.commits[1] = ("c" * 40, project.commits[1][1])
    project.commits += [("d" * 40, "feat: elsewhere"), ("e" * 40, "feat: elsewhere too")]

    prompt = project.new_cycle()

    assert "this run's commit phase made 2 commits after it. Another 2 commits arrived" in prompt
    assert "in between, not from this run's commit phase." in prompt
    assert "elsewhere" not in project.handover()
    assert "- `cccccccccccc` fix: count eligible observations" in project.handover()


def test_a_passed_analysis_stays_passed_when_only_others_landed(project: _Project) -> None:
    project.develop("completed", "Built all of it.")
    project.analyse("completed")
    project.commits.append(("d" * 40, "feat: elsewhere"))

    prompt = project.new_cycle()

    assert "this run's commit phase made no commit after it. Another 1 commit arrived" in prompt
    assert "in between, not from this run's commit phase." in prompt
    assert "hints from an earlier cycle" not in prompt


def test_a_hand_over_that_cannot_be_written_is_not_mentioned(
    project: _Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    _failed_then_fixed_without_an_analysis(project)

    def refuse(_self: FsWorkspace, _src: str, _dest: str, *, overwrite: bool = False) -> None:
        raise OSError(f"disk full, overwrite={overwrite}")

    monkeypatch.setattr(FsWorkspace, "move", refuse)

    assert last_cycle_note(project.workspace, run=_RUN) == ""


@pytest.mark.parametrize("phase", ["development", "planning_analysis"])
def test_only_planning_is_told(project: _Project, phase: str) -> None:
    _failed_then_fixed_without_an_analysis(project)
    project.workspace.write(".agent/PLAN.md", "# Plan")

    assert "## The last cycle" not in project.prompt(phase=phase, previous="planning")


def test_a_verdict_on_the_plan_is_not_a_verdict_on_the_work(project: _Project) -> None:
    project.workspace.write(
        ".agent/artifacts/planning_analysis_decision.md",
        "---\ntype: planning_analysis_decision\nstatus: completed\n---\n## Summary\n- [SUM-1] ok\n",
    )
    phase_event_after_agent_run(
        effect=InvokeAgentEffect(
            agent_name="dev", phase="planning_analysis", prompt_file="PROMPT.md"
        ),
        config=UnifiedConfig(),
        policy_bundle=_bundle(),
        workspace=project.workspace,
        display=MagicMock(),
        state=PipelineState(phase="planning_analysis", run_id=_RUN),
    )

    assert not project.workspace.exists(LAST_CYCLE_RECORD_PATH)
