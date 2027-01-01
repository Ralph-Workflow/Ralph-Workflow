from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.pipeline import run_loop
from tests.plan_fixtures import development_result_markdown
from tests.scenarios._run_soak import WORK_FILE, AgentCall, SoakRun, git

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.display.parallel_display import ParallelDisplay
    from ralph.pipeline.state import PipelineState
    from ralph.policy.models import PipelinePolicy

pytestmark = [
    pytest.mark.subprocess_e2e,
    pytest.mark.timeout_seconds(60),
]

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_run_that_only_committed_an_edit_of_the_user_did_not_do_the_request": (
        "a run that starts with an edit of AGENTS.md now plans and develops, so its ending is the "
        "one of a run that did the request; the ending of a run without planning is asserted in "
        "tests/pipeline/test_the_end_of_a_run_says_what_is_open_e2e.py"
    ),
}

_SUCCESS = "Pipeline completed successfully."
_MINE = "notes-of-the-user.txt"


def _ending(soak: SoakRun) -> list[str]:
    report = (soak.root / ".agent" / "artifacts" / "run_time_report.md").read_text(encoding="utf-8")
    section = report.partition("## Ending\n")[2].partition("\n\n")[0]
    return [line.partition("] ")[2] for line in section.splitlines()]


def _develop_and_ask_for_an_analysis(soak: SoakRun, _call: AgentCall) -> bool:
    (soak.root / WORK_FILE).write_text("VALUE = 1\n", encoding="utf-8")
    (soak.root / ".agent" / "artifacts" / "development_result.md").write_text(
        development_result_markdown("example").replace("status: completed", "status: partial"),
        encoding="utf-8",
    )
    return True


def test_a_run_whose_work_landed_and_passed_its_analysis_is_successful(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    soak = SoakRun(
        tmp_path, monkeypatch, hooks={("development", 1): _develop_and_ask_for_an_analysis}
    )
    soak.seed()

    outcome = soak.run()

    head = git(soak.root, "rev-parse", "HEAD")[:8]
    assert outcome.phases[-2:] == ("development_commit", "development_analysis")
    assert _ending(soak) == [
        _SUCCESS,
        "Cycles done: 1 of 1.",
        f"Published: {head} on main.",
        "Project check: passed on this commit.",
        f"Last analysis: `completed` at {head}.",
        "To go on, run `ralph`. It plans new cycles from PROMPT.md.",
    ]


def test_a_short_round_that_needs_no_analysis_is_successful(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    soak = SoakRun(tmp_path, monkeypatch)
    soak.seed()

    outcome = soak.run()

    assert "development_analysis" not in outcome.phases
    ending = _ending(soak)
    assert ending[0] == _SUCCESS
    assert (
        "Last analysis: none in this run. "
        "Commits of rounds too short for an analysis under the policy: 1."
    ) in ending


def _add_a_file(soak: SoakRun, call: AgentCall) -> bool:
    (soak.root / "src" / f"{call.phase}.py").write_text("LATE = 1\n", encoding="utf-8")
    return False


def _leave_an_open_commit_and_ask_for_two_cycles(soak: SoakRun) -> None:
    soak.hooks[("development", 1)] = _develop_and_ask_for_an_analysis
    soak.hooks[("development_analysis", 1)] = _add_a_file
    config = soak.root / ".agent" / "ralph-workflow.toml"
    config.write_text(
        config.read_text(encoding="utf-8").replace("developer_iters = 1", "developer_iters = 2"),
        encoding="utf-8",
    )


def _assert_the_commit_of_the_first_cycle_is_open(soak: SoakRun) -> None:
    headline, *facts = _ending(soak)
    assert headline == "Pipeline completed with open work: commits not analysed: 1."
    assert any(
        "Commits of rounds too short for an analysis under the policy: 1." in fact for fact in facts
    )


def test_a_short_cycle_does_not_excuse_the_commit_an_earlier_cycle_left_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    soak = SoakRun(tmp_path, monkeypatch)
    soak.seed()
    _leave_an_open_commit_and_ask_for_two_cycles(soak)

    outcome = soak.run()

    assert outcome.phases.count("development") == 2
    assert outcome.phases.count("development_analysis") == 1
    _assert_the_commit_of_the_first_cycle_is_open(soak)


def test_an_interruption_between_two_cycles_does_not_excuse_the_open_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    soak = SoakRun(tmp_path, monkeypatch)
    soak.seed()
    _leave_an_open_commit_and_ask_for_two_cycles(soak)
    original = run_loop.record_phase_exit

    def stop_when_the_cycle_is_counted(
        display: ParallelDisplay,
        before: PipelineState,
        after: PipelineState,
        elapsed: float | None,
        policy: PipelinePolicy,
    ) -> None:
        if after.outer_progress != before.outer_progress:
            raise KeyboardInterrupt
        original(display, before, after, elapsed, policy)

    with monkeypatch.context() as patched:
        patched.setattr(run_loop, "record_phase_exit", stop_when_the_cycle_is_counted)
        stopped = soak.run()
    soak.hooks.clear()
    soak.hooks[("development", 1)] = _add_a_file

    outcome = soak.resume()

    assert stopped.final_state is not None
    assert str(stopped.final_state.phase) == "planning"
    assert outcome.phases.count("development") == 1
    _assert_the_commit_of_the_first_cycle_is_open(soak)


def test_files_the_user_had_before_are_committed_first_and_are_not_open_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    soak = SoakRun(
        tmp_path, monkeypatch, hooks={("development", 1): _develop_and_ask_for_an_analysis}
    )
    soak.seed()
    (soak.root / _MINE).write_text("mine\n", encoding="utf-8")

    outcome = soak.run()

    assert outcome.phases[:3] == ("development_commit_review", "development_commit", "planning")
    assert _MINE in git(soak.root, "ls-files").splitlines()
    assert _ending(soak)[0] == _SUCCESS


def test_the_commit_of_files_from_before_the_run_is_not_counted_as_its_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    soak = SoakRun(tmp_path, monkeypatch)
    soak.seed()
    (soak.root / _MINE).write_text("mine\n", encoding="utf-8")

    outcome = soak.run()

    assert "development_analysis" not in outcome.phases
    headline, *facts = _ending(soak)
    assert headline == _SUCCESS
    assert any("under the policy: 1." in fact for fact in facts)


@pytest.mark.parametrize("touched", [False, True])
def test_a_file_of_the_user_that_ralph_leaves_out_is_open_only_when_the_run_changed_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, touched: bool
) -> None:
    def develop(soak: SoakRun, call: AgentCall) -> bool:
        if touched:
            (soak.root / _MINE).write_text("changed by the agent\n", encoding="utf-8")
        return _develop_and_ask_for_an_analysis(soak, call)

    soak = SoakRun(tmp_path, monkeypatch, hooks={("development", 1): develop})
    soak.seed()
    git(soak.primary, "config", "status.showUntrackedFiles", "no")
    (soak.root / _MINE).write_text("mine\n", encoding="utf-8")

    outcome = soak.run()

    assert "development_analysis" in outcome.phases
    assert git(soak.root, "ls-files", "--others", "--", _MINE) == _MINE
    headline, *facts = _ending(soak)
    if touched:
        assert headline == "Pipeline completed with open work: uncommitted changes."
        assert f"Uncommitted changes: {_MINE}." in facts
    else:
        assert headline == _SUCCESS
        assert f"Uncommitted since before this run: {_MINE}." in facts


def test_a_run_that_started_with_an_edit_of_the_user_did_the_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    soak = SoakRun(tmp_path, monkeypatch)
    soak.seed()
    agents = soak.root / "AGENTS.md"
    agents.write_text(agents.read_text(encoding="utf-8") + "A note.\n", encoding="utf-8")

    outcome = soak.run()

    assert "planning" in outcome.phases
    headline, *facts = _ending(soak)
    assert headline == _SUCCESS
    assert "Cycles done: 1 of 1." in facts
