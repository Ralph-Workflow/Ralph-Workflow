from __future__ import annotations

from pathlib import Path

import pytest
from git import Repo

from ralph.config.bootstrap import auto_seed_default_git_exclude, auto_seed_default_gitignore
from ralph.git.commit_review import untrack_engine_internal_files
from ralph.git.proposal_seal import seal_pending
from ralph.phases import PhaseContext
from ralph.phases.commit_review import (
    CommitReviewApproved,
    CommitReviewRejected,
    handle_commit_review_phase,
    is_log_or_checkpoint_of_ralph,
)
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.workspace.fs import FsWorkspace

pytestmark = [pytest.mark.timeout_seconds(5), pytest.mark.subprocess_e2e]

_ARTIFACT_PATH = ".agent/artifacts/commit_review.md"


def _approve(repo_root: Path) -> None:
    untrack_engine_internal_files(repo_root, is_log_or_checkpoint_of_ralph)
    auto_seed_default_gitignore(repo_root)
    auto_seed_default_git_exclude(repo_root)
    tree_sha = seal_pending(repo_root, "run", 1).tree_sha
    path = repo_root / _ARTIFACT_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntype: commit_review\nverdict: approve\ntree_sha: {tree_sha}\n---\n",
        encoding="utf-8",
    )


def _run_phase(repo_root: Path) -> list[object]:
    context = PhaseContext.construct(
        workspace=FsWorkspace(repo_root),
        registry=object(),
        chain_manager=object(),
        pipeline_policy=object(),
        artifacts_policy=object(),
        agents_policy=object(),
    )
    effect = InvokeAgentEffect(
        agent_name="dev",
        phase="development_commit_review",
        prompt_file="cleanup.txt",
        run_id="phase-test-run",
        iteration="1",
    )
    return handle_commit_review_phase(effect, context)


def _tracked(repo_root: Path, rel_path: str, text: str) -> Path:
    path = repo_root / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    repo = Repo(repo_root)
    try:
        repo.index.add([rel_path])
        repo.index.commit(f"track {rel_path}")
    finally:
        repo.close()
    return path


_POLICY = "docs/ralph-workflow-policy/verification-policy.md"
_CHURNED_LINE = (
    "The census is current: 8 hold only BLOCKED rows of tmp/verify/profile_last_run.json.\n"
)


def test_an_approved_proposal_that_adds_volatile_evidence_to_the_policy_is_rejected(
    tmp_git_repo: Path,
) -> None:
    policy = _tracked(tmp_git_repo, _POLICY, "# Verification policy\n")
    policy.write_text("# Verification policy\n" + _CHURNED_LINE, encoding="utf-8")
    _approve(tmp_git_repo)

    events = _run_phase(tmp_git_repo)

    assert len(events) == 1
    event = events[0]
    assert isinstance(event, CommitReviewRejected)
    assert event.hard is True
    assert "tmp/verify/profile_last_run.json" in event.reason
    assert _POLICY in event.reason


def test_the_same_text_outside_the_policy_corpus_is_still_approved(tmp_git_repo: Path) -> None:
    notes = _tracked(tmp_git_repo, "docs/notes.md", "# Notes\n")
    notes.write_text("# Notes\n" + _CHURNED_LINE, encoding="utf-8")
    _approve(tmp_git_repo)

    events = _run_phase(tmp_git_repo)

    assert [type(event) for event in events] == [CommitReviewApproved]


def test_an_approved_proposal_that_downgrades_a_guard_to_advisory_is_rejected(
    tmp_git_repo: Path,
) -> None:
    row = "| Run every gate | Gate-script owner | a check that cannot run blocks the run | {} |\n"
    policy = _tracked(tmp_git_repo, _POLICY, row.format("deterministic: make verify"))
    policy.write_text(row.format("advisory: make verify is slow; review: weekly"), encoding="utf-8")
    _approve(tmp_git_repo)

    events = _run_phase(tmp_git_repo)

    assert len(events) == 1
    event = events[0]
    assert isinstance(event, CommitReviewRejected)
    assert event.hard is True
    assert "Run every gate: deterministic enforcement replaced by advisory" in event.reason


_DEFERRAL = (
    "RALPH-FACT: profile_currentness_deferral: RALPH-PENDING make profiles-status "
    "(assumed 2026-11-27); review trigger: when the {count} non-current profiles are "
    "current{status}\n"
)


def test_an_approved_proposal_that_records_a_run_timestamp_in_the_policy_is_rejected(
    tmp_git_repo: Path,
) -> None:
    policy = _tracked(tmp_git_repo, _POLICY, _DEFERRAL.format(count=10, status=""))
    policy.write_text(
        _DEFERRAL.format(count=9, status="; gate-behaviour-proofs OK at 2026-11-28T01:19:21.697Z"),
        encoding="utf-8",
    )
    _approve(tmp_git_repo)

    events = _run_phase(tmp_git_repo)

    assert len(events) == 1
    event = events[0]
    assert isinstance(event, CommitReviewRejected)
    assert event.hard is True
    assert "2026-11-28T01:19:21.697Z" in event.reason


def test_a_calendar_review_date_added_to_the_policy_is_still_approved(
    tmp_git_repo: Path,
) -> None:
    policy = _tracked(tmp_git_repo, _POLICY, "# Verification policy\n")
    policy.write_text(
        "# Verification policy\n\nDated gate-lane review (2026-11-27): every profile is current.\n",
        encoding="utf-8",
    )
    _approve(tmp_git_repo)

    events = _run_phase(tmp_git_repo)

    assert [type(event) for event in events] == [CommitReviewApproved]


def test_rewording_a_line_that_keeps_its_existing_run_timestamp_is_still_approved(
    tmp_git_repo: Path,
) -> None:
    line = "The profile last passed at 2026-11-27T12:01:43.753Z{}.\n"
    policy = _tracked(tmp_git_repo, _POLICY, line.format(" and is BLOCKED by tooling"))
    policy.write_text(line.format(""), encoding="utf-8")
    _approve(tmp_git_repo)

    events = _run_phase(tmp_git_repo)

    assert [type(event) for event in events] == [CommitReviewApproved]


_GUARD_ROW = (
    "| `suite-budget-ratchet` Suite budget ratchet | Test owner | advisory: the canonical gate "
    "make verify {state}; review: when make verify passes inside its budget |\n"
)


def test_an_approved_proposal_that_records_run_measurements_in_the_policy_is_rejected(
    tmp_git_repo: Path,
) -> None:
    policy = _tracked(tmp_git_repo, _POLICY, _GUARD_ROW.format(state="is red on its cap (exit 5)"))
    policy.write_text(
        _GUARD_ROW.format(
            state="passes exit 0 (42.939% of the 540.0s budget, 231.87s charged, 259.083s wall)"
        ),
        encoding="utf-8",
    )
    _approve(tmp_git_repo)

    events = _run_phase(tmp_git_repo)

    assert len(events) == 1
    event = events[0]
    assert isinstance(event, CommitReviewRejected)
    assert event.hard is True
    assert "42.939%" in event.reason


def test_a_round_configured_budget_added_to_the_policy_is_still_approved(
    tmp_git_repo: Path,
) -> None:
    policy = _tracked(tmp_git_repo, _POLICY, "# Verification policy\n")
    policy.write_text(
        "# Verification policy\n\nThe suite runs inside a 540.0s budget with a 270.0s limit.\n",
        encoding="utf-8",
    )
    _approve(tmp_git_repo)

    events = _run_phase(tmp_git_repo)

    assert [type(event) for event in events] == [CommitReviewApproved]


_REVIEW = "Dated gate-lane review ({date}, {scope}): every declared profile {verdict}.\n"


def test_an_approved_proposal_that_appends_another_gate_lane_review_is_rejected(
    tmp_git_repo: Path,
) -> None:
    first = _REVIEW.format(date="2026-11-27", scope="monthly review", verdict="passed")
    policy = _tracked(tmp_git_repo, _POLICY, "# Verification policy\n\n" + first)
    later = _REVIEW.format(
        date="2026-11-28", scope="later instance", verdict="ran again on a busy host"
    )
    policy.write_text("# Verification policy\n\n" + first + "\n" + later, encoding="utf-8")
    _approve(tmp_git_repo)

    events = _run_phase(tmp_git_repo)

    assert len(events) == 1
    event = events[0]
    assert isinstance(event, CommitReviewRejected)
    assert event.hard is True
    assert "gate-lane review" in event.reason


def test_replacing_the_gate_lane_review_when_it_falls_due_is_still_approved(
    tmp_git_repo: Path,
) -> None:
    old = _REVIEW.format(date="2026-10-28", scope="monthly review", verdict="passed")
    policy = _tracked(tmp_git_repo, _POLICY, "# Verification policy\n\n" + old)
    new = _REVIEW.format(date="2026-11-28", scope="monthly review", verdict="passed")
    policy.write_text("# Verification policy\n\n" + new, encoding="utf-8")
    _approve(tmp_git_repo)

    events = _run_phase(tmp_git_repo)

    assert [type(event) for event in events] == [CommitReviewApproved]
