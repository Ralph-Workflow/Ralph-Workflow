from __future__ import annotations

from pathlib import Path

import pytest

from ralph.pipeline.state import PipelineState
from ralph.pipeline.unneeded_analysis import analysis_was_not_needed
from ralph.policy.loader import load_policy
from ralph.prompts.last_cycle import (
    last_analysis,
    record_analysis_not_needed,
    record_analysis_verdict,
    record_development_commit,
    record_round_started,
)
from ralph.workspace.fs import FsWorkspace

_POLICY = load_policy(Path(__file__).parents[2] / "ralph" / "policy" / "defaults").pipeline
_COMMIT = PipelineState(phase="development_commit")
_FINAL = PipelineState(phase="development_final_commit_review")


@pytest.mark.parametrize(
    ("before", "after", "not_needed"),
    [
        (_COMMIT, _FINAL, True),
        (_COMMIT, PipelineState(phase="development_analysis"), False),
        (PipelineState(phase="development_analysis"), _FINAL, False),
        (PipelineState(phase="development"), _FINAL, False),
        (_COMMIT.copy_with(post_commit_phase_override=_FINAL.phase), _FINAL, False),
        (_COMMIT, _FINAL.copy_with(cycle_timebox_redirects=1), False),
        (_COMMIT, _FINAL.copy_with(dev_timebox_redirect_reason="limit"), False),
    ],
)
def test_only_the_policy_itself_makes_an_analysis_unneeded(
    before: PipelineState, after: PipelineState, *, not_needed: bool
) -> None:
    assert analysis_was_not_needed(before, after, _POLICY) is not_needed


def test_commits_count_again_after_the_next_analysis(tmp_path: Path) -> None:
    workspace = FsWorkspace(tmp_path)
    record_analysis_not_needed(workspace)
    assert last_analysis(workspace, run="a") is None
    record_round_started(workspace, run="a")
    record_development_commit(workspace, "1" * 40, "feat: short")
    record_analysis_not_needed(workspace)
    record_development_commit(workspace, "2" * 40, "feat: left over")

    before = last_analysis(workspace, run="a")
    workspace.write(".agent/verdict.md", "Fine.")
    record_analysis_verdict(
        workspace,
        run="a",
        artifact_type="verdict",
        artifact_path=".agent/verdict.md",
        status="completed",
        passed=True,
        commit="2" * 40,
    )
    record_development_commit(workspace, "3" * 40, "feat: later")
    after = last_analysis(workspace, run="a")
    record_analysis_not_needed(workspace)
    let_through = last_analysis(workspace, run="a")

    assert before is not None
    assert (before.commits_after, before.commits_let_through) == (1, 1)
    assert after is not None
    assert (after.commits_after, after.commits_let_through) == (1, 0)
    assert let_through is not None
    assert (let_through.commits_after, let_through.commits_let_through) == (0, 1)


def test_a_short_cycle_lets_only_its_own_commits_through(tmp_path: Path) -> None:
    workspace = FsWorkspace(tmp_path)
    record_round_started(workspace, run="a", cycle=0)
    record_development_commit(workspace, "1" * 40, "feat: after the last analysis")
    record_round_started(workspace, run="a", cycle=1)
    record_development_commit(workspace, "2" * 40, "feat: first short round")
    record_analysis_not_needed(workspace, cycle=1)
    record_round_started(workspace, run="a", cycle=1)
    record_development_commit(workspace, "3" * 40, "feat: second short round")
    record_analysis_not_needed(workspace, cycle=1)

    found = last_analysis(workspace, run="a")

    assert found is not None
    assert (found.commits_after, found.commits_let_through) == (1, 2)


def test_commits_of_a_cycle_whose_start_was_not_recorded_stay_open(tmp_path: Path) -> None:
    workspace = FsWorkspace(tmp_path)
    record_round_started(workspace, run="a", cycle=0)
    record_development_commit(workspace, "1" * 40, "feat: after the last analysis")
    record_analysis_not_needed(workspace, cycle=1)

    found = last_analysis(workspace, run="a")

    assert found is not None
    assert (found.commits_after, found.commits_let_through) == (1, 0)


def test_all_rounds_of_a_short_cycle_are_let_through_together(tmp_path: Path) -> None:
    workspace = FsWorkspace(tmp_path)
    record_round_started(workspace, run="a", cycle=1)
    record_development_commit(workspace, "1" * 40, "feat: round stopped after its commit")
    record_round_started(workspace, run="a", cycle=1)
    record_development_commit(workspace, "2" * 40, "feat: second round")
    record_analysis_not_needed(workspace, cycle=1)

    found = last_analysis(workspace, run="a")

    assert found is not None
    assert (found.commits_after, found.commits_let_through) == (0, 2)
