from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ralph.config.models import UnifiedConfig
from ralph.git.proposal_seal import prune, seal_pending
from ralph.phases.commit_review import CommitReviewApproved, CommitReviewRejected
from ralph.phases.required_artifacts import read_validation_retry_hint
from ralph.pipeline.reducer import reduce
from ralph.pipeline.run_loop import resolve_initial_state
from ralph.policy.loader import load_policy

if TYPE_CHECKING:
    from ralph.pipeline.state import PipelineState
    from ralph.policy.models import PolicyBundle

pytestmark = [pytest.mark.timeout_seconds(10), pytest.mark.required_auto_integrate_e2e]

_DEFAULTS_DIR = Path(__file__).resolve().parents[2] / "ralph" / "policy" / "defaults"

_HEAD_README = "test"
_USER_README = "user's uncommitted edit\n"
_USER_NOTES = "user's uncommitted new file\n"
_PROPOSAL_ONLY = "added by the rejected iteration\n"


def _bundle() -> PolicyBundle:
    return load_policy(_DEFAULTS_DIR)


def _head_sha(repo_root: Path) -> str:
    head_path = repo_root / ".git" / "HEAD"
    head = head_path.read_text(encoding="utf-8").strip()
    if head.startswith("ref: "):
        ref_path = repo_root / ".git" / head.removeprefix("ref: ")
        return ref_path.read_text(encoding="utf-8").strip()
    return head


def _ref_file(repo_root: Path, ref: str) -> Path:
    return repo_root / ".git" / ref


def _start_run(repo_root: Path) -> PipelineState:
    return resolve_initial_state(
        config=UnifiedConfig(),
        policy_bundle=_bundle(),
        initial_state=None,
        counter_overrides=None,
        pipeline_deps=None,
        pro_hooks=None,
        state_factory=None,
        workspace_root=repo_root,
    )


def _reject(repo_root: Path, start_state: PipelineState, run_id: str) -> PipelineState:
    readme = repo_root / "README.md"
    proposal_only = repo_root / "proposal_only.txt"
    readme.write_text("developer change\n", encoding="utf-8")
    proposal_only.write_text(_PROPOSAL_ONLY, encoding="utf-8")

    seal = seal_pending(repo_root, run_id=run_id, iteration="0")
    rejected_state, _ = reduce(
        start_state.copy_with(phase="development_commit_review"),
        CommitReviewRejected(reason="rejected proposal", ref=seal.ref, hard=True),
        _bundle().pipeline,
    )
    assert rejected_state.rollback_pending is True
    assert rejected_state.rollback_ref == seal.ref
    return rejected_state


def _run_pending_rollback(repo_root: Path, state: PipelineState) -> PipelineState:
    return resolve_initial_state(
        config=UnifiedConfig(),
        policy_bundle=_bundle(),
        initial_state=state,
        counter_overrides=None,
        pipeline_deps=None,
        pro_hooks=None,
        state_factory=None,
        workspace_root=repo_root,
    )


def test_dirty_run_start_rollback_restores_the_baseline_not_head(tmp_git_repo: Path) -> None:
    repo_root = Path(tmp_git_repo)
    readme = repo_root / "README.md"
    notes = repo_root / "user_notes.txt"
    proposal_only = repo_root / "proposal_only.txt"
    readme.write_text(_USER_README, encoding="utf-8")
    notes.write_text(_USER_NOTES, encoding="utf-8")
    user_readme_bytes = readme.read_bytes()
    user_notes_bytes = notes.read_bytes()

    start_state = _start_run(repo_root)
    baseline_ref = start_state.rollback_baseline_ref
    assert baseline_ref is not None, "a dirty tree at run start must record a baseline seal"
    baseline_file = _ref_file(repo_root, baseline_ref)
    assert baseline_file.exists(), "the recorded baseline must resolve"

    rejected_state = _reject(repo_root, start_state, run_id="run-dirty")
    assert rejected_state.rollback_baseline_ref == baseline_ref

    head_before = _head_sha(repo_root)
    rolled_back = _run_pending_rollback(repo_root, rejected_state)
    assert rolled_back.rollback_pending is False

    assert readme.read_bytes() == user_readme_bytes
    assert notes.read_bytes() == user_notes_bytes
    assert not proposal_only.exists()
    assert readme.read_text(encoding="utf-8") != _HEAD_README
    assert _head_sha(repo_root) == head_before


def test_clean_run_start_rollback_restores_head(tmp_git_repo: Path) -> None:
    repo_root = Path(tmp_git_repo)
    readme = repo_root / "README.md"
    proposal_only = repo_root / "proposal_only.txt"
    assert readme.read_text(encoding="utf-8") == _HEAD_README

    start_state = _start_run(repo_root)
    assert start_state.rollback_baseline_ref is None, "a clean tree records no baseline seal"

    rejected_state = _reject(repo_root, start_state, run_id="run-clean")
    rolled_back = _run_pending_rollback(repo_root, rejected_state)
    assert rolled_back.rollback_pending is False

    assert readme.read_text(encoding="utf-8") == _HEAD_README
    assert not proposal_only.exists()


def test_baseline_seal_never_writes_the_real_index(tmp_git_repo: Path) -> None:
    repo_root = Path(tmp_git_repo)
    readme = repo_root / "README.md"
    notes = repo_root / "user_notes.txt"
    index_path = repo_root / ".git" / "index"
    readme.write_text(_USER_README, encoding="utf-8")
    notes.write_text(_USER_NOTES, encoding="utf-8")
    index_before = index_path.read_bytes()

    start_state = _start_run(repo_root)

    assert start_state.rollback_baseline_ref is not None
    assert index_path.read_bytes() == index_before, (
        "the baseline seal must build its tree through a temporary index and "
        "never write the repository's real .git/index"
    )


def test_the_baseline_ref_survives_the_proposal_sweep(tmp_git_repo: Path) -> None:
    repo_root = Path(tmp_git_repo)
    notes = repo_root / "user_notes.txt"
    notes.write_text(_USER_NOTES, encoding="utf-8")

    start_state = _start_run(repo_root)
    baseline_ref = start_state.rollback_baseline_ref
    assert baseline_ref is not None
    assert not baseline_ref.startswith("refs/ralph/proposals/")

    proposal = seal_pending(repo_root, run_id="run-sweep", iteration="0")
    pruned = prune(repo_root)

    assert proposal.ref in pruned, "the proposal sweep must still prune the proposal refs it owns"
    baseline_file = _ref_file(repo_root, baseline_ref)
    assert baseline_file.exists(), "the baseline ref must be excluded from proposal pruning"


def test_a_rejection_of_work_present_at_run_start_is_a_refused_rollback(
    tmp_git_repo: Path,
) -> None:
    repo_root = Path(tmp_git_repo)
    readme = repo_root / "README.md"
    readme.write_text(_USER_README, encoding="utf-8")
    start_state = _start_run(repo_root)
    assert start_state.rollback_baseline_ref is not None

    seal = seal_pending(repo_root, run_id="run-preexisting", iteration="0")
    rejected_state, _ = reduce(
        start_state.copy_with(phase="development_commit_review"),
        CommitReviewRejected(
            reason="Protected document overwritten: README.md", ref=seal.ref, hard=True
        ),
        _bundle().pipeline,
    )
    rolled_back = _run_pending_rollback(repo_root, rejected_state)

    assert rolled_back.rollback_pending is False
    assert rolled_back.rollback_ref == seal.ref
    assert rolled_back.last_error is not None
    assert "already in the working tree when the run started" in rolled_back.last_error
    assert readme.read_text(encoding="utf-8") == _USER_README


@pytest.mark.parametrize("present_at_run_start", [False, True])
def test_a_rejection_fixable_in_place_keeps_the_work_and_tells_development(
    tmp_git_repo: Path,
    present_at_run_start: bool,
) -> None:
    repo_root = Path(tmp_git_repo)
    work = repo_root / "tool.py"
    if present_at_run_start:
        work.write_text(_PROPOSAL_ONLY, encoding="utf-8")
    start_state = _start_run(repo_root)
    work.write_text(_PROPOSAL_ONLY, encoding="utf-8")

    seal = seal_pending(repo_root, run_id="run-in-place", iteration="0")
    rejected_state, _ = reduce(
        start_state.copy_with(phase="development_commit_review"),
        CommitReviewRejected(
            reason="tool.py adds a bypass", ref=seal.ref, hard=True, fixable_in_place=True
        ),
        _bundle().pipeline,
    )
    continued = _run_pending_rollback(repo_root, rejected_state)

    assert continued.phase == "development"
    assert continued.rollback_pending is False
    assert continued.rollback_ref is None
    assert work.read_text(encoding="utf-8") == _PROPOSAL_ONLY
    hint = read_validation_retry_hint(repo_root, "development")
    assert "tool.py adds a bypass" in hint
    assert "still in the working tree" in hint
    assert "rolled back" not in hint

    approved, _ = reduce(
        continued.copy_with(phase="development_commit_review"),
        CommitReviewApproved(tree_sha=seal.tree_sha),
        _bundle().pipeline,
    )
    assert continued.rejected_work_kept is True
    assert approved.rejected_work_kept is False
