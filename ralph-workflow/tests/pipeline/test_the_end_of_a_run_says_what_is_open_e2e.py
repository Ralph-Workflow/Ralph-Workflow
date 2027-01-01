from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ralph.config.models import UnifiedConfig
from ralph.git.changes_before_run import remember_changes_before_run
from ralph.phases.phase_timing_record import PhaseTimingRecord
from ralph.pipeline.publication_gate import PublicationGateRun, check_publication_gate
from ralph.pipeline.rebase_state import RebaseState
from ralph.pipeline.run_ending import ending_of_run
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import load_policy
from ralph.project_policy.markers import POLICY_OPEN_POINTS_REL_PATH
from ralph.prompts.last_cycle import (
    LAST_CYCLE_PATH,
    LAST_CYCLE_RECORD_PATH,
    record_analysis_verdict,
    record_cut_round,
    record_development_commit,
    record_round_started,
)
from ralph.workspace.fs import FsWorkspace
from tests._scenario_git import commit_file, git

if TYPE_CHECKING:
    from ralph.pipeline.run_ending import RunEnding

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(30)]

_POLICY = load_policy(Path(__file__).parents[2] / "ralph" / "policy" / "defaults").pipeline
_CONFIG = UnifiedConfig.model_validate(
    {"general": {"auto_integrate_enabled": True, "auto_integrate_target": "main"}}
)
_RED = PublicationGateRun(
    exit_code=1,
    output="".join(f"❌ {name} failed in 16.41s\n" for name in ("audits", "lint", "types", "docs")),
)
_TOO_SLOW = PublicationGateRun(
    exit_code=2, output="Lint exceeded its 60 second timeout\n❌ Lint failed in 60.2s\n"
)
_PASSED = PublicationGateRun(exit_code=0, output="")
_SUCCESS = "Pipeline completed successfully."


@pytest.fixture
def run(tmp_git_repo: Path) -> Path:
    git(tmp_git_repo, "checkout", "-q", "-B", "main")
    (tmp_git_repo / ".git" / "info" / "exclude").write_text(".agent\n", encoding="utf-8")
    commit_file(tmp_git_repo, "PROMPT.md", "Do the work\n", "docs: prompt")
    commit_file(
        tmp_git_repo,
        "docs/ralph-workflow-policy/verification-policy.md",
        "# Verification\n\nRALPH-FACT: authoritative_verify_command: `make verify`\n",
        "docs: policy",
    )
    return tmp_git_repo


def _state(**fields: object) -> PipelineState:
    state = PipelineState(
        phase="complete",
        rebase=RebaseState(last_target="main"),
        phase_timings=(
            PhaseTimingRecord(
                phase="planning",
                iteration=0,
                started_at=0.0,
                elapsed=timedelta(seconds=1),
                elapsed_seconds=1,
            ),
        ),
    )
    return state.copy_with(**fields)


def _check(root: Path, result: PublicationGateRun) -> None:
    check_publication_gate(root, "HEAD", runner=lambda *_: result)


def _end(root: Path, state: PipelineState | None = None) -> RunEnding:
    return ending_of_run(root, state or _state(), config=_CONFIG, policy=_POLICY)


def _analyse(root: Path, state: PipelineState, status: str) -> None:
    FsWorkspace(root).write(".agent/verdict.md", "Finding.")
    record_analysis_verdict(
        FsWorkspace(root),
        run=state.run_id,
        artifact_type="verdict",
        artifact_path=".agent/verdict.md",
        status=status,
        passed=status == "completed",
        commit=git(root, "rev-parse", "HEAD"),
    )


def _origin(root: Path) -> None:
    git(root, "init", "-q", "--bare", str(root / ".agent" / "origin.git"))
    git(root, "remote", "add", "origin", str(root / ".agent" / "origin.git"))


def test_a_clean_run_is_called_successful(run: Path) -> None:
    _origin(run)
    git(run, "push", "-q", "origin", "main")
    _check(run, _PASSED)
    counter = next(name for name, c in _POLICY.budget_counters.items() if c.tracks_budget)
    state = _state(budget_caps={counter: 3}, outer_progress={counter: 3})
    _analyse(run, state, "completed")
    head = git(run, "rev-parse", "HEAD")

    ending = _end(run, state)

    assert ending.headline == _SUCCESS
    assert ending.facts == (
        "Cycles done: 3 of 3.",
        f"Published: {head[:8]} on main and on origin.",
        "Project check: passed on this commit.",
        f"Last analysis: `completed` at {head[:8]}.",
        "To go on, run `ralph`. It plans new cycles from PROMPT.md.",
    )


def test_a_run_that_never_planned_says_that_the_request_was_not_worked_on(run: Path) -> None:
    ending = _end(run, _state(phase_timings=()))

    assert ending.headline.startswith("Pipeline completed with open work: PROMPT.md not worked on")
    assert ending.facts[0] == ("PROMPT.md was not worked on: the first phase, planning, never ran.")
    assert ending.facts[-1] == ("To go on, run `ralph`. It plans new cycles from PROMPT.md.")


def test_a_red_project_check_is_named_in_the_headline_with_its_steps_and_output(run: Path) -> None:
    _check(run, _RED)

    ending = _end(run)

    assert ending.headline == "Pipeline completed with open work: project check red."
    assert (
        "Project check: red on this commit, exit 1. "
        "Failed: audits; lint; types and more. Output: .agent/publication_gate/output.log"
    ) in ending.facts


def test_a_run_that_never_planned_did_not_work_on_the_request(run: Path) -> None:
    _check(run, _PASSED)

    ending = _end(run, _state(phase_timings=()))

    assert ending.headline == "Pipeline completed with open work: PROMPT.md not worked on."
    assert ("PROMPT.md was not worked on: the first phase, planning, never ran.") in ending.facts


def test_a_check_that_only_ran_out_of_time_says_so(run: Path) -> None:
    _check(run, _TOO_SLOW)

    ending = _end(run)

    assert ending.headline.endswith("project check failed on time only.")


def test_a_check_of_an_older_state_is_not_reported_for_the_last_commit(run: Path) -> None:
    _check(run, _PASSED)
    commit_file(run, "later.txt", "later\n", "feat: later")

    ending = _end(run)

    assert ending.headline == "Pipeline completed with open work: project check not run."
    assert (
        "Project check: not run on this commit. On an earlier state it ended: passed."
    ) in ending.facts


def test_a_check_that_never_ran_says_so(run: Path) -> None:
    ending = _end(run)

    assert ending.headline == "Pipeline completed with open work: project check not run."
    assert "Project check: not run on this commit." in ending.facts


def test_a_check_with_another_command_does_not_count(run: Path) -> None:
    _check(run, _PASSED)
    policy = run / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.write_text(
        "# Verification\n\nRALPH-FACT: authoritative_verify_command: `make all`\n",
        encoding="utf-8",
    )

    assert "Project check: not run on this commit." in _end(run).facts


def test_a_check_whose_commit_cannot_be_read_is_not_called_passed(run: Path) -> None:
    _check(run, _PASSED)
    (run / ".git" / "HEAD").write_text("damaged\n", encoding="utf-8")

    ending = _end(run)

    assert (
        ending.headline == "Pipeline ended. Could not be checked: "
        "last commit; state of the checkout; last project check."
    )
    assert "The last commit could not be read." in ending.facts
    assert "The last project check could not be read." in ending.facts


def test_an_analysis_that_did_not_pass_stays_open_with_the_commits_after_it(run: Path) -> None:
    _check(run, _PASSED)
    state = _state()
    _analyse(run, state, "failed")
    analysed = git(run, "rev-parse", "HEAD")
    record_development_commit(FsWorkspace(run), "f" * 40, "fix: later")

    ending = _end(run, state)

    assert ending.headline == (
        "Pipeline completed with open work: last analysis `failed`; commits not analysed: 1."
    )
    assert (
        f"Last analysis: `failed` at {analysed[:8]}. Commits not analysed: 1. "
        f"Report: {LAST_CYCLE_PATH}"
    ) in ending.facts
    assert "Finding." in (run / LAST_CYCLE_PATH).read_text(encoding="utf-8")


def test_a_damaged_record_of_the_last_analysis_is_not_called_successful(run: Path) -> None:
    _check(run, _PASSED)
    _analyse(run, _state(), "failed")
    (run / LAST_CYCLE_RECORD_PATH).write_text("damaged", encoding="utf-8")

    ending = _end(run)

    assert ending.headline == "Pipeline ended. Could not be checked: last analysis."
    assert "The last analysis could not be read." in ending.facts


def test_an_analysis_is_reported_although_its_report_cannot_be_written(run: Path) -> None:
    _check(run, _PASSED)
    state = _state()
    _analyse(run, state, "failed")
    (run / f"{LAST_CYCLE_PATH}.new").mkdir(parents=True)

    assert _end(run, state).headline == "Pipeline completed with open work: last analysis `failed`."


def test_what_is_open_and_what_could_not_be_checked_are_both_named(run: Path) -> None:
    _check(run, _RED)
    _analyse(run, _state(), "failed")
    (run / LAST_CYCLE_RECORD_PATH).write_text("{}", encoding="utf-8")

    assert _end(run).headline == (
        "Pipeline completed with open work: project check red. Could not be checked: last analysis."
    )


def test_damaged_open_points_are_not_called_successful(run: Path) -> None:
    _check(run, _PASSED)
    FsWorkspace(run).write(POLICY_OPEN_POINTS_REL_PATH, "damaged")

    ending = _end(run)

    assert ending.headline != _SUCCESS
    assert "earlier points unknown because their record was damaged" in ending.headline


def test_an_analysis_of_another_run_is_not_reported(run: Path) -> None:
    _analyse(run, _state(), "failed")

    assert "Last analysis: none in this run." in _end(run).facts


def test_commits_after_a_passed_analysis_stay_open(run: Path) -> None:
    _check(run, _PASSED)
    state = _state()
    _analyse(run, state, "completed")
    for number in range(3):
        record_development_commit(FsWorkspace(run), f"{number}" * 40, "fix: later")

    ending = _end(run, state)

    assert ending.headline == "Pipeline completed with open work: commits not analysed: 3."
    analysed = git(run, "rev-parse", "HEAD")[:8]
    assert (
        f"Last analysis: `completed` at {analysed}. Commits not analysed: 3. "
        f"Report: {LAST_CYCLE_PATH}"
    ) in ending.facts


def test_a_round_cut_off_after_a_passed_analysis_stays_open(run: Path) -> None:
    _check(run, _PASSED)
    state = _state()
    _analyse(run, state, "completed")
    record_cut_round(FsWorkspace(run), run=state.run_id)

    ending = _end(run, state)

    assert ending.headline == "Pipeline completed with open work: last development round cut off."
    assert any("The last development round was cut off." in fact for fact in ending.facts)


def test_work_that_was_never_analysed_stays_open(run: Path) -> None:
    _check(run, _PASSED)
    state = _state()
    record_round_started(FsWorkspace(run), run=state.run_id)
    record_development_commit(FsWorkspace(run), "f" * 40, "feat: work")

    ending = _end(run, state)

    assert ending.headline == "Pipeline completed with open work: commits not analysed: 1."
    assert (
        f"Last analysis: none in this run. Commits not analysed: 1. Report: {LAST_CYCLE_PATH}"
    ) in ending.facts


def test_an_analysis_of_an_earlier_request_does_not_count_for_the_current_one(run: Path) -> None:
    state = _state()
    _analyse(run, state, "failed")
    commit_file(run, "PROMPT.md", "Do other work\n", "docs: new request")
    _check(run, _PASSED)

    ending = _end(run, state)

    assert ending.headline == (
        "Pipeline completed with open work: no analysis for the current PROMPT.md."
    )
    assert (
        "Last analysis: none for the current PROMPT.md. The one before it ended `failed`."
    ) in ending.facts


@pytest.mark.parametrize("name", ["new.txt", "PROMPT.md"])
def test_uncommitted_changes_stay_open(run: Path, name: str) -> None:
    _check(run, _PASSED)
    (run / name).write_text("changed\n", encoding="utf-8")

    ending = _end(run)

    assert ending.headline == "Pipeline completed with open work: uncommitted changes."
    assert f"Uncommitted changes: {name}." in ending.facts


def test_changes_from_before_the_run_are_named_but_not_open(run: Path) -> None:
    _check(run, _PASSED)
    for name in ("a.txt", "b.txt", "c.txt", "d.txt", "PROMPT.md"):
        (run / name).write_text("mine\n", encoding="utf-8")
    remember_changes_before_run(run)
    (run / "a.txt").write_text("mine\n", encoding="utf-8")

    ending = _end(run)

    assert ending.headline == _SUCCESS
    assert (
        "Uncommitted since before this run: PROMPT.md, a.txt, b.txt and 2 more."
    ) in ending.facts


def test_a_file_from_before_the_run_that_changed_since_is_open(run: Path) -> None:
    _check(run, _PASSED)
    (run / "mine.txt").write_text("mine\n", encoding="utf-8")
    (run / "gone.txt").symlink_to("mine.txt")
    remember_changes_before_run(run)
    (run / "mine.txt").write_text("changed\n", encoding="utf-8")
    (run / "new.txt").write_text("new\n", encoding="utf-8")

    ending = _end(run)

    assert ending.headline == "Pipeline completed with open work: uncommitted changes."
    assert (
        "Uncommitted changes: mine.txt, new.txt. Uncommitted since before this run: gone.txt."
    ) in ending.facts


def test_a_damaged_note_about_earlier_changes_is_not_called_successful(run: Path) -> None:
    _check(run, _PASSED)
    remember_changes_before_run(run)
    (run / ".git" / "ralph-run-start-changes").write_text("damaged", encoding="utf-8")

    assert _end(run).headline == "Pipeline ended. Could not be checked: state of the checkout."


def test_a_missing_target_branch_stays_open(run: Path) -> None:
    _check(run, _PASSED)
    git(run, "branch", "-m", "main", "trunk")
    head = git(run, "rev-parse", "HEAD")[:8]

    ending = _end(run)

    assert ending.headline == "Pipeline completed with open work: target branch main missing."
    assert f"Not published: {head}. The target branch main does not exist." in ending.facts


def test_a_target_branch_that_cannot_be_read_is_not_called_published(run: Path) -> None:
    _check(run, _PASSED)
    git(run, "checkout", "-q", "-b", "work")
    (run / ".git" / "refs" / "heads" / "main").write_text("damaged\n", encoding="utf-8")

    assert "Could not be checked: last commit" in _end(run).headline


def test_a_run_that_was_not_asked_to_publish_is_not_called_open(run: Path) -> None:
    _check(run, _PASSED)
    git(run, "branch", "-m", "main", "trunk")
    config = UnifiedConfig.model_validate({"general": {"auto_integrate_enabled": False}})
    head = git(run, "rev-parse", "HEAD")[:8]

    ending = ending_of_run(run, _state(), config=config, policy=_POLICY)

    assert ending.headline == _SUCCESS
    assert f"Last commit: {head}. Publishing is turned off." in ending.facts


def test_a_commit_that_is_not_on_the_remote_is_not_called_published(run: Path) -> None:
    _check(run, _PASSED)
    _origin(run)
    head = git(run, "rev-parse", "HEAD")[:8]

    ending = _end(run)

    assert ending.headline == "Pipeline completed with open work: last commit not on origin."
    assert f"Not published: {head} is on main, but not on origin." in ending.facts


def test_a_commit_that_is_not_on_the_target_branch_is_not_called_published(run: Path) -> None:
    git(run, "checkout", "-q", "-b", "work")
    commit_file(run, "work.txt", "work\n", "feat: work")
    _check(run, _PASSED)
    head = git(run, "rev-parse", "HEAD")[:8]

    ending = _end(run)

    assert ending.headline == "Pipeline completed with open work: last commit not on main."
    assert f"Not published: {head} is not on main." in ending.facts


def test_open_points_of_the_policy_review_are_counted(run: Path) -> None:
    _check(run, _PASSED)
    point = {"number": 1, "text": "A hole", "sent_back": True, "reports": []}
    record = {
        "points": [point, {**point, "number": 2}],
        "last_number": 2,
        "reviews": 1,
        "follow_up": False,
        "commits": [],
        "reviewed_tree": "",
        "decision_digest": "",
        "record_lost": False,
    }
    FsWorkspace(run).write(POLICY_OPEN_POINTS_REL_PATH, json.dumps(record))

    ending = _end(run)

    assert ending.headline == "Pipeline completed with open work: policy review 2 open points."
    assert f"Policy review: 2 open points. Record: {POLICY_OPEN_POINTS_REL_PATH}" in ending.facts
