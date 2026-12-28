from __future__ import annotations

import functools
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from git import Actor, Repo

from ralph.git.commit_result import CommitCreationResult
from ralph.git.proposal_seal import rollback, seal_pending
from ralph.pipeline.commit_executor import (
    execute_commit_effect,
    get_last_commit_error,
)
from ralph.pipeline.effects import CommitEffect
from ralph.pipeline.events import PipelineEvent
from ralph.policy.loader import load_policy

if TYPE_CHECKING:
    from ralph.policy.models import PolicyBundle

pytestmark = pytest.mark.timeout_seconds(5)

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_size_hook_keeps_mutually_dependent_files_in_one_commit": (
        "KEEP the one-way dependency scenario. Commit executor owner, real Git lane on "
        "split recovery changes, one small checkout. Review when hook retry changes. "
        "The hook requires three files together and the final tree must match approval."
    ),
    "test_size_hook_splits_approved_tree_and_rolls_back_later_rejection": (
        "KEEP content rejection coverage. Commit executor owner, on hook changes, "
        "real Git lane, one temporary repository. Review on changes to tree approval. "
        "The hook checks each batch and the test checks the ref and index after rejection."
    ),
    "test_detached_head_resolves_branch_from_opts": (
        "consolidated the three detached head branch resolution tests (branch argument, "
        "feature_branch argument, and FEATURE_BRANCH environment variable) into "
        "test_detached_head_reattaches_to_branch_before_commit on a single repository "
        "to stay within the test CPU budget"
    ),
    "test_detached_head_resolves_branch_from_env": (
        "consolidated the three detached head branch resolution tests (branch argument, "
        "feature_branch argument, and FEATURE_BRANCH environment variable) into "
        "test_detached_head_reattaches_to_branch_before_commit on a single repository "
        "to stay within the test CPU budget"
    ),
    "test_the_proposal_identity_advances_with_every_rejection_attempt": (
        "REPLACE: share an explicit durable run_id across attempt/cycle states so the "
        "iteration segment can advance without relying on the retired literal 'run' alias"
    ),
    "test_two_independent_runs_seal_distinct_proposal_refs": (
        "KEEP nearest retention coverage; ADD distinct-fault two-run namespace proof that "
        "independent PipelineState.run_id values seal under different refs/ralph/proposals "
        "paths and neither uses the literal 'run' segment"
    ),
    "test_two_rejections_seal_two_distinct_restorable_proposal_refs": (
        "REPLACE: seal under a durable per-run identity from commit_review_proposal_identity "
        "instead of the retired literal 'run' segment"
    ),
    "test_proposal_run_identity_survives_checkpoint_round_trip": (
        "KEEP two-run seal coverage; ADD distinct durability proof that PipelineState.run_id "
        "round-trips through checkpoint JSON into commit_review_proposal_identity"
    ),
    "test_literal_run_alias_is_refused_as_pipeline_run_identity": (
        "KEEP two-run seal coverage; ADD distinct refusal proof that the literal 'run' "
        "segment cannot be stored as PipelineState.run_id"
    ),
    "test_a_rejecting_commit_hook_routes_its_rejection_to_development_until_fixed": (
        "KEEP the commit failure routing tests; ADD real-git proof that a pre-commit hook "
        "printing a stdout progress line and a stderr rejection reaches the event, the "
        "development retry hint and development routing, and that the fixed tree commits"
    ),
    "test_an_unchanged_hook_rejected_tree_fails_only_after_the_no_progress_limit": (
        "KEEP the commit-recovery cap tests; ADD the bound for hook rejections: the shared "
        "no-progress limit on an unchanged rejected tree, reset by a changed tree"
    ),
    "test_a_long_hook_output_is_bounded_and_keeps_the_rejection_line": (
        "ADD distinct proof that a hook output above the 8 KB bound keeps its rejection line"
    ),
}

_TEMPLATE_BRANCH = "main"

_TEMPLATE_CONFIG: tuple[tuple[str, str, str], ...] = (
    ("user", "name", "Test User"),
    ("user", "email", "test@example.com"),
    ("gc", "auto", "0"),
    ("core", "fsync", "none"),
    ("commit", "gpgSign", "false"),
)

_COPY_IGNORE = shutil.ignore_patterns("hooks", "*.sample", "description", "branches")


@functools.lru_cache(maxsize=1)
def _get_commit_executor_template() -> Path:
    base = Path(tempfile.mkdtemp(prefix="commit-executor-template-"))
    repo = Repo.init(base, initial_branch=_TEMPLATE_BRANCH)
    writer = repo.config_writer()
    for section, option, value in _TEMPLATE_CONFIG:
        writer.set_value(section, option, value)
    writer.release()
    actor = Actor("Test User", "test@example.com")
    (base / "initial.txt").write_text("initial content", encoding="utf-8")
    (base / ".gitignore").write_text(".agent/\n", encoding="utf-8")
    repo.index.add(["initial.txt", ".gitignore"])
    repo.index.commit("initial commit", author=actor, committer=actor)
    repo.close()
    return base


@functools.cache
def _template_for_branch(branch: str) -> Path:
    base = _get_commit_executor_template()
    if branch == _TEMPLATE_BRANCH:
        return base
    variant = Path(tempfile.mkdtemp(prefix=f"commit-executor-template-{branch}-"))
    shutil.rmtree(variant)
    shutil.copytree(base, variant)
    repo = Repo(variant)
    repo.git.branch("-M", branch)
    repo.close()
    return variant


def _init_test_git_repo(repo_root: Path, branch: str = "main") -> Repo:
    template = _template_for_branch(branch)
    shutil.copytree(template, repo_root, dirs_exist_ok=True, ignore=_COPY_IGNORE)
    return Repo(repo_root)


def _create_commit_message_artifact(repo_root: Path, message: str = "fix: update file") -> Path:
    artifact = repo_root / ".agent" / "artifacts" / "commit_message.md"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text(
        f"---\ntype: commit\nsubject: {message}\n---\n",
        encoding="utf-8",
    )
    return artifact


def _proposal_refs(repo_root: Path) -> list[str]:
    git_dir = repo_root / ".git"
    proposals = git_dir / "refs" / "ralph" / "proposals"
    refs: set[str] = set()
    if proposals.is_dir():
        for path in proposals.rglob("*"):
            if path.is_file():
                refs.add(f"refs/ralph/proposals/{path.relative_to(proposals).as_posix()}")
    packed = git_dir / "packed-refs"
    if packed.is_file():
        for raw_line in packed.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith(("#", "^")):
                continue
            parts = line.split()
            if len(parts) == 2 and parts[1].startswith("refs/ralph/proposals/"):
                refs.add(parts[1])
    return sorted(refs)


def _write_proposal_ref(repo_root: Path, ref: str, sha: str) -> None:
    path = repo_root / ".git" / ref
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{sha}\n", encoding="utf-8")


def _policy_bundle_with_retention(retention: int) -> PolicyBundle:
    defaults_dir = Path(__file__).resolve().parents[1] / "ralph" / "policy" / "defaults"
    bundle = load_policy(defaults_dir)
    commit_review = bundle.pipeline.commit_review.model_copy(
        update={"proposal_retention": retention}
    )
    pipeline = bundle.pipeline.model_copy(update={"commit_review": commit_review})
    return bundle.model_copy(update={"pipeline": pipeline})


def test_detached_head_reattaches_to_branch_before_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _init_test_git_repo(tmp_path, "feature-branch")
    initial_sha = repo.head.commit.hexsha

    repo.git.checkout(initial_sha)
    assert repo.head.is_detached

    test_file = tmp_path / "initial.txt"
    test_file.write_text("modified content", encoding="utf-8")

    message_file = _create_commit_message_artifact(tmp_path, "feat: update initial file")

    event = execute_commit_effect(
        CommitEffect(message_file=str(message_file)),
        tmp_path,
        branch="feature-branch",
    )

    assert event == PipelineEvent.COMMIT_SUCCESS
    repo = Repo(tmp_path)
    assert not repo.head.is_detached
    assert repo.active_branch.name == "feature-branch"
    assert repo.head.commit.message.splitlines()[0] == "feat: update initial file"

    first_commit_sha = repo.head.commit.hexsha
    repo.git.checkout(first_commit_sha)
    assert repo.head.is_detached

    test_file.write_text("new work", encoding="utf-8")
    message_file2 = _create_commit_message_artifact(tmp_path, "feat: add work file")

    event2 = execute_commit_effect(
        CommitEffect(message_file=str(message_file2)),
        tmp_path,
        feature_branch="feature-branch",
    )

    assert event2 == PipelineEvent.COMMIT_SUCCESS
    repo = Repo(tmp_path)
    assert not repo.head.is_detached
    assert repo.active_branch.name == "feature-branch"

    second_commit_sha = repo.head.commit.hexsha
    repo.git.checkout(second_commit_sha)
    assert repo.head.is_detached

    monkeypatch.setenv("FEATURE_BRANCH", "feature-branch")

    test_file.write_text("env work", encoding="utf-8")
    message_file3 = _create_commit_message_artifact(tmp_path, "feat: env work")

    event3 = execute_commit_effect(
        CommitEffect(message_file=str(message_file3)),
        tmp_path,
    )

    assert event3 == PipelineEvent.COMMIT_SUCCESS
    repo = Repo(tmp_path)
    assert not repo.head.is_detached
    assert repo.active_branch.name == "feature-branch"


def test_repairable_git_state_stale_index_lock_repaired_and_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _init_test_git_repo(tmp_path, "main")

    work_file = tmp_path / "initial.txt"
    work_file.write_text("updated work", encoding="utf-8")

    git_dir = tmp_path / ".git"
    index_lock = git_dir / "index.lock"
    index_lock.write_text("99999999\n", encoding="utf-8")
    stale_time = time.time() - 60
    os.utime(index_lock, (stale_time, stale_time))

    monkeypatch.setattr(
        "ralph.git._lock_recovery._lock_has_no_live_holder", lambda *_a, **_kw: "dead"
    )
    monkeypatch.setattr("ralph.git.operations._lock_has_no_live_holder", lambda *_a, **_kw: "dead")
    message_file = _create_commit_message_artifact(tmp_path, "feat: lock recovery")

    event = execute_commit_effect(
        CommitEffect(message_file=str(message_file)),
        tmp_path,
    )

    assert event == PipelineEvent.COMMIT_SUCCESS
    assert not index_lock.exists()


def test_commit_creation_failure_records_last_error(tmp_path: Path) -> None:
    _init_test_git_repo(tmp_path, "main")

    work_file = tmp_path / "initial.txt"
    work_file.write_text("content", encoding="utf-8")

    message_file = _create_commit_message_artifact(tmp_path, "feat: failing commit")

    mock_create_commit = MagicMock(
        return_value=CommitCreationResult.failed("simulated commit failure")
    )

    event = execute_commit_effect(
        CommitEffect(message_file=str(message_file)),
        tmp_path,
        create_commit_fn=mock_create_commit,
    )

    assert event == PipelineEvent.COMMIT_FAILURE
    last_err = get_last_commit_error()
    assert last_err is not None
    assert "simulated commit failure" in last_err


def test_detached_head_commit_failure_not_routed_to_failed_terminal_and_clears_completed(
    tmp_path: Path,
) -> None:
    from ralph.pipeline.reducer import reduce
    from ralph.pipeline.state import PipelineState
    from ralph.policy.loader import load_policy

    defaults_dir = Path(__file__).resolve().parents[1] / "ralph" / "policy" / "defaults"
    policy = load_policy(defaults_dir).pipeline

    repo = _init_test_git_repo(tmp_path, "feature-branch")
    initial_sha = repo.head.commit.hexsha

    repo.git.checkout(initial_sha)
    assert repo.head.is_detached

    work_file = tmp_path / "initial.txt"
    work_file.write_text("modified for failure test", encoding="utf-8")
    message_file = _create_commit_message_artifact(tmp_path, "feat: failing commit")

    mock_create_commit = MagicMock(
        return_value=CommitCreationResult.failed("GitOperationError: detached HEAD commit failure")
    )

    event = execute_commit_effect(
        CommitEffect(message_file=str(message_file)),
        tmp_path,
        branch="feature-branch",
        create_commit_fn=mock_create_commit,
    )

    assert event == PipelineEvent.COMMIT_FAILURE
    last_err = get_last_commit_error()
    assert last_err is not None

    state = PipelineState(
        phase="development_commit",
        previous_phase="development_commit_review",
        pending_cycle_outcome="completed",
        last_error=last_err,
    )
    next_state, _ = reduce(state, event, policy)

    assert next_state.phase != "failed_terminal", (
        "Must route to automated recovery, not failed_terminal"
    )
    assert next_state.phase in ("development_commit_review", "commit_recovery")
    assert next_state.pending_cycle_outcome is None, (
        "Phase display must not report completed for failed commit"
    )


def test_detached_head_auto_repaired_commit_succeeds_without_failed_terminal(
    tmp_path: Path,
) -> None:
    from ralph.pipeline.reducer import reduce
    from ralph.pipeline.state import PipelineState
    from ralph.policy.loader import load_policy

    defaults_dir = Path(__file__).resolve().parents[1] / "ralph" / "policy" / "defaults"
    policy = load_policy(defaults_dir).pipeline

    repo = _init_test_git_repo(tmp_path, "feature-branch")
    initial_sha = repo.head.commit.hexsha

    repo.git.checkout(initial_sha)
    assert repo.head.is_detached

    work_file = tmp_path / "initial.txt"
    work_file.write_text("modified for auto-repair success", encoding="utf-8")
    message_file = _create_commit_message_artifact(tmp_path, "feat: auto repaired commit")

    event = execute_commit_effect(
        CommitEffect(message_file=str(message_file)),
        tmp_path,
        branch="feature-branch",
    )

    assert event == PipelineEvent.COMMIT_SUCCESS
    repo = Repo(tmp_path)
    assert not repo.head.is_detached
    assert repo.active_branch.name == "feature-branch"

    state = PipelineState(
        phase="development_commit",
        previous_phase="development_commit_review",
        pending_cycle_outcome="completed",
    )
    next_state, _ = reduce(state, event, policy)
    assert next_state.phase != "failed_terminal"
    assert next_state.phase in ("development_analysis", "development_final_commit_review")


def test_sha_bound_staging_succeeds_when_tree_sha_matches(tmp_path: Path) -> None:
    from ralph.config.bootstrap import auto_seed_default_git_exclude
    from ralph.git.operations import write_tree

    repo = _init_test_git_repo(tmp_path, "main")
    auto_seed_default_git_exclude(tmp_path)
    work_file = tmp_path / "initial.txt"
    work_file.write_text("updated content for sha bound test", encoding="utf-8")
    repo.index.add(["initial.txt"])
    expected_tree = write_tree(tmp_path)

    message_file = _create_commit_message_artifact(tmp_path, "feat: sha bound test")
    event = execute_commit_effect(
        CommitEffect(message_file=str(message_file), expected_tree_sha=expected_tree),
        tmp_path,
        branch="main",
    )
    assert event == PipelineEvent.COMMIT_SUCCESS


def test_sha_bound_staging_fails_when_tree_sha_mismatches(tmp_path: Path) -> None:
    _ = _init_test_git_repo(tmp_path, "main")
    work_file = tmp_path / "initial.txt"
    work_file.write_text("updated content for sha bound failure test", encoding="utf-8")

    message_file = _create_commit_message_artifact(tmp_path, "feat: sha bound test")
    event = execute_commit_effect(
        CommitEffect(
            message_file=str(message_file),
            expected_tree_sha="1111111111111111111111111111111111111111",
        ),
        tmp_path,
        branch="main",
    )
    assert event == PipelineEvent.COMMIT_FAILURE
    last_err = get_last_commit_error()
    assert last_err is not None
    assert "does not match approved tree SHA" in last_err


def test_execute_commit_effect_prunes_proposals_on_success(tmp_path: Path) -> None:
    _ = _init_test_git_repo(tmp_path, "main")
    work_file = tmp_path / "initial.txt"
    work_file.write_text("updated content for prune test", encoding="utf-8")

    pruned = False
    captured: dict[str, object] = {}

    def _mock_prune(root: Path, **kwargs: object) -> list[str]:
        nonlocal pruned
        pruned = True
        captured["root"] = root
        captured.update(kwargs)
        return ["refs/ralph/proposals/test/1"]

    message_file = _create_commit_message_artifact(tmp_path, "feat: prune test")
    event = execute_commit_effect(
        CommitEffect(message_file=str(message_file)),
        tmp_path,
        branch="main",
        prune_fn=_mock_prune,
    )
    assert event == PipelineEvent.COMMIT_SUCCESS
    assert pruned is True
    assert captured["root"] == tmp_path
    assert captured["max_retained"] == 10
    assert captured["run_id"] is None
    assert captured["keep_refs"] == ()


def test_rejected_proposal_ref_survives_a_later_successful_commit(tmp_path: Path) -> None:
    _init_test_git_repo(tmp_path, "main")
    tracked = tmp_path / "initial.txt"
    rejected_extra = tmp_path / "rejected_extra.bin"

    tracked.write_text("rejected content\n", encoding="utf-8")
    rejected_extra.write_bytes(b"rejected\x00bytes\x01")
    rejected_seal = seal_pending(tmp_path, "run-reject", 1)
    assert rejected_seal.ref == "refs/ralph/proposals/run-reject/1"
    rollback(tmp_path, rejected_seal.ref)
    assert tracked.read_text(encoding="utf-8") == "initial content"
    assert not rejected_extra.exists()

    tracked.write_text("approved content\n", encoding="utf-8")
    approved_seal = seal_pending(tmp_path, "run-reject", 2)
    message_file = _create_commit_message_artifact(tmp_path, "feat: approved work")
    event = execute_commit_effect(
        CommitEffect(
            message_file=str(message_file),
            expected_tree_sha=approved_seal.tree_sha,
        ),
        tmp_path,
        branch="main",
    )
    assert event == PipelineEvent.COMMIT_SUCCESS

    assert "refs/ralph/proposals/run-reject/1" in _proposal_refs(tmp_path)

    repo = Repo(tmp_path)
    repo.git.checkout(rejected_seal.ref, "--", ".")
    assert tracked.read_text(encoding="utf-8") == "rejected content\n"
    assert rejected_extra.read_bytes() == b"rejected\x00bytes\x01"


def test_commit_prune_honours_the_policy_proposal_retention_limit(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    _init_test_git_repo(repo_root, "main")

    repo = Repo(repo_root)
    head_sha = repo.head.commit.hexsha
    rejection_ref = "refs/ralph/proposals/run-x/4"

    def _setup_proposals() -> None:
        for iteration in (1, 2, 3):
            _write_proposal_ref(repo_root, f"refs/ralph/proposals/run-x/{iteration}", head_sha)
        if rejection_ref not in _proposal_refs(repo_root):
            tracked = repo_root / "initial.txt"
            tracked.write_text("rejected content\n", encoding="utf-8")
            rejected_seal = seal_pending(repo_root, "run-x", 4)
            rollback(repo_root, rejected_seal.ref)

    content_index = 0

    def _commit_with_policy(policy_bundle: PolicyBundle | None) -> list[str]:
        nonlocal content_index
        content_index += 1
        tracked = repo_root / "initial.txt"
        tracked.write_text(f"approved content {content_index}\n", encoding="utf-8")
        message_file = _create_commit_message_artifact(repo_root, "feat: retention sweep")
        event = execute_commit_effect(
            CommitEffect(message_file=str(message_file)),
            repo_root,
            branch="main",
            policy_bundle=policy_bundle,
        )
        assert event == PipelineEvent.COMMIT_SUCCESS
        return _proposal_refs(repo_root)

    _setup_proposals()
    tight_refs = _commit_with_policy(_policy_bundle_with_retention(1))

    _setup_proposals()
    wide_refs = _commit_with_policy(_policy_bundle_with_retention(10))

    policy_file = repo_root / ".agent" / "pipeline.toml"
    policy_file.parent.mkdir(parents=True, exist_ok=True)
    policy_file.write_text("[commit_review]\nproposal_retention = 1\n", encoding="utf-8")
    _setup_proposals()
    workspace_refs = _commit_with_policy(None)

    assert rejection_ref in tight_refs
    assert rejection_ref in wide_refs
    assert rejection_ref in workspace_refs
    assert [ref for ref in tight_refs if ref != rejection_ref] == []
    assert [ref for ref in workspace_refs if ref != rejection_ref] == []
    assert "refs/ralph/proposals/run-x/1" in wide_refs


def test_a_rejected_proposal_ref_survives_a_later_commit_of_the_same_tree(
    tmp_path: Path,
) -> None:
    _init_test_git_repo(tmp_path, "main")
    tracked = tmp_path / "initial.txt"

    tracked.write_text("shared content\n", encoding="utf-8")
    rejected_seal = seal_pending(tmp_path, "run-reject", 1)
    rollback(tmp_path, rejected_seal.ref)
    assert tracked.read_text(encoding="utf-8") == "initial content"

    tracked.write_text("shared content\n", encoding="utf-8")
    approved_seal = seal_pending(tmp_path, "run-reject", 2)
    assert approved_seal.tree_sha == rejected_seal.tree_sha
    message_file = _create_commit_message_artifact(tmp_path, "feat: approved work")
    event = execute_commit_effect(
        CommitEffect(
            message_file=str(message_file),
            expected_tree_sha=approved_seal.tree_sha,
        ),
        tmp_path,
        branch="main",
    )
    assert event == PipelineEvent.COMMIT_SUCCESS

    surviving = _proposal_refs(tmp_path)
    assert "refs/ralph/proposals/run-reject/1" in surviving

    repo = Repo(tmp_path)
    try:
        repo.git.checkout(rejected_seal.ref, "--", ".")
    finally:
        repo.close()
    assert tracked.read_text(encoding="utf-8") == "shared content\n"


def test_proposal_run_identity_survives_checkpoint_round_trip() -> None:
    from ralph.pipeline.effect_router import commit_review_proposal_identity
    from ralph.pipeline.state import PipelineState

    state = PipelineState(phase="development", run_id="durable-run-42")
    loaded = PipelineState.model_validate_json(state.model_dump_json())

    assert loaded.run_id == "durable-run-42"
    assert commit_review_proposal_identity(loaded) == ("durable-run-42", "1-1")


def test_literal_run_alias_is_refused_as_pipeline_run_identity() -> None:
    from pydantic import ValidationError

    from ralph.pipeline.state import PipelineState

    with pytest.raises(ValidationError):
        PipelineState(phase="development", run_id="run")


def test_the_proposal_identity_advances_with_every_rejection_attempt() -> None:
    from ralph.pipeline.effect_router import commit_review_proposal_identity
    from ralph.pipeline.state import PipelineState

    run_id = "attempt-cycle-run"
    first = commit_review_proposal_identity(PipelineState(phase="development", run_id=run_id))
    second = commit_review_proposal_identity(
        PipelineState(phase="development", run_id=run_id, commit_review_rejections=1)
    )
    later_cycle = commit_review_proposal_identity(
        PipelineState(
            phase="development",
            run_id=run_id,
            outer_progress={"iteration": 1},
        )
    )

    assert first[0] == second[0] == later_cycle[0] == run_id
    assert first[0] != "run"
    assert len({first[1], second[1], later_cycle[1]}) == 3


def test_two_independent_runs_seal_distinct_proposal_refs(tmp_path: Path) -> None:
    from ralph.pipeline.effect_router import commit_review_proposal_identity
    from ralph.pipeline.state import PipelineState

    _init_test_git_repo(tmp_path, "main")
    tracked = tmp_path / "initial.txt"

    run_a = PipelineState(phase="development", run_id="run-alpha")
    run_b = PipelineState(phase="development", run_id="run-beta")
    identity_a = commit_review_proposal_identity(run_a)
    identity_b = commit_review_proposal_identity(run_b)

    assert identity_a[0] != identity_b[0]
    assert "run" not in {identity_a[0], identity_b[0]}
    assert identity_a == ("run-alpha", "1-1")
    assert identity_b == ("run-beta", "1-1")

    tracked.write_text("run a rejected\n", encoding="utf-8")
    seal_a = seal_pending(tmp_path, identity_a[0], identity_a[1])
    rollback(tmp_path, seal_a.ref)

    tracked.write_text("run b rejected\n", encoding="utf-8")
    seal_b = seal_pending(tmp_path, identity_b[0], identity_b[1])

    assert seal_a.ref == "refs/ralph/proposals/run-alpha/1-1"
    assert seal_b.ref == "refs/ralph/proposals/run-beta/1-1"
    assert seal_a.ref != seal_b.ref

    surviving = _proposal_refs(tmp_path)
    assert seal_a.ref in surviving
    assert seal_b.ref in surviving

    message_file = _create_commit_message_artifact(tmp_path, "feat: run b lands")
    event = execute_commit_effect(
        CommitEffect(
            message_file=str(message_file),
            expected_tree_sha=seal_b.tree_sha,
        ),
        tmp_path,
        branch="main",
        run_id=identity_b[0],
        rollback_ref=seal_b.ref,
    )
    assert event == PipelineEvent.COMMIT_SUCCESS

    after_commit = _proposal_refs(tmp_path)
    assert seal_a.ref in after_commit

    repo = Repo(tmp_path)
    try:
        repo.git.checkout(seal_a.ref, "--", ".")
    finally:
        repo.close()
    assert tracked.read_text(encoding="utf-8") == "run a rejected\n"


def test_two_rejections_seal_two_distinct_restorable_proposal_refs(tmp_path: Path) -> None:
    from ralph.pipeline.effect_router import commit_review_proposal_identity
    from ralph.pipeline.state import PipelineState

    _init_test_git_repo(tmp_path, "main")
    tracked = tmp_path / "initial.txt"
    run_id, first_iteration = commit_review_proposal_identity(
        PipelineState(phase="development", run_id="rejection-pair")
    )
    _, second_iteration = commit_review_proposal_identity(
        PipelineState(
            phase="development",
            run_id=run_id,
            commit_review_rejections=1,
        )
    )

    tracked.write_text("first attempt\n", encoding="utf-8")
    first = seal_pending(tmp_path, run_id, first_iteration)
    rollback(tmp_path, first.ref)

    tracked.write_text("second attempt\n", encoding="utf-8")
    second = seal_pending(tmp_path, run_id, second_iteration)

    assert run_id != "run"
    assert first.ref != second.ref
    assert first.ref == f"refs/ralph/proposals/{run_id}/{first_iteration}"
    assert second.ref == f"refs/ralph/proposals/{run_id}/{second_iteration}"
    repo = Repo(tmp_path)
    try:
        assert repo.git.rev_parse(first.ref)
        assert repo.git.rev_parse(second.ref)
        repo.git.checkout(first.ref, "--", ".")
    finally:
        repo.close()
    assert tracked.read_text(encoding="utf-8") == "first attempt\n"


_REJECTING_PRE_COMMIT_HOOK = """#!/bin/sh
echo " social-proof verifier ..."
if git show :claims.md | grep -q UNSOURCED; then
  echo "SOCIAL-PROOF BLOCK: claims.md states an unsourced count" >&2
  exit 1
fi
"""


def _install_rejecting_pre_commit_hook(repo_root: Path, repo: Repo) -> None:
    hook = repo_root / ".githooks" / "pre-commit"
    hook.parent.mkdir()
    hook.write_text(_REJECTING_PRE_COMMIT_HOOK, encoding="utf-8")
    hook.chmod(0o755)
    repo.index.add([".githooks/pre-commit"])
    actor = Actor("Test User", "test@example.com")
    repo.index.commit("chore: add pre-commit hook", author=actor, committer=actor)
    repo.git.config("core.hooksPath", ".githooks")


def _stage_claims(repo_root: Path, repo: Repo, content: str) -> str:
    from ralph.git.operations import write_tree

    (repo_root / "claims.md").write_text(content, encoding="utf-8")
    repo.index.add(["claims.md"])
    return write_tree(repo_root)


def test_a_rejecting_commit_hook_routes_its_rejection_to_development_until_fixed(
    tmp_path: Path,
) -> None:
    from ralph.config.bootstrap import auto_seed_default_git_exclude
    from ralph.phases.required_artifacts import read_validation_retry_hint
    from ralph.pipeline.commit_hook_feedback import leave_commit_hook_feedback
    from ralph.pipeline.events import CommitHookRejected
    from ralph.pipeline.reducer import reduce
    from ralph.pipeline.state import PipelineState

    policy = load_policy(Path(__file__).resolve().parents[1] / "ralph" / "policy" / "defaults")
    repo = _init_test_git_repo(tmp_path, "main")
    auto_seed_default_git_exclude(tmp_path)
    _install_rejecting_pre_commit_hook(tmp_path, repo)
    head_before = repo.head.commit.hexsha
    rejected_tree = _stage_claims(tmp_path, repo, "1,000,000 users (UNSOURCED)\n")
    message_file = _create_commit_message_artifact(tmp_path, "docs: add claims")

    event = execute_commit_effect(
        CommitEffect(message_file=str(message_file), expected_tree_sha=rejected_tree),
        tmp_path,
        branch="main",
    )

    assert isinstance(event, CommitHookRejected)
    assert event.tree_sha == rejected_tree
    assert "SOCIAL-PROOF BLOCK: claims.md states an unsourced count" in event.hook_output
    assert "social-proof verifier" in event.hook_output
    assert repo.head.commit.hexsha == head_before
    commit_state = PipelineState(
        phase="development_commit", previous_phase="development_commit_review"
    )
    routed, _ = reduce(commit_state, event, policy.pipeline)
    assert routed.phase == "development"
    assert routed.last_error is not None
    assert "SOCIAL-PROOF BLOCK: claims.md states an unsourced count" in routed.last_error
    assert leave_commit_hook_feedback(tmp_path, policy.pipeline, "development_commit", event)
    development_hint = read_validation_retry_hint(tmp_path, "development")
    assert "SOCIAL-PROOF BLOCK: claims.md states an unsourced count" in development_hint

    fixed_tree = _stage_claims(tmp_path, repo, "Used by our own team (source: README, 2026)\n")
    _create_commit_message_artifact(tmp_path, "docs: add sourced claims")
    fixed = execute_commit_effect(
        CommitEffect(message_file=str(message_file), expected_tree_sha=fixed_tree),
        tmp_path,
        branch="main",
    )

    assert fixed == PipelineEvent.COMMIT_SUCCESS
    assert Repo(tmp_path).head.commit.tree.hexsha == fixed_tree
    landed, _ = reduce(routed.copy_with(phase="development_commit"), fixed, policy.pipeline)
    assert landed.phase != "failed_terminal"


@pytest.mark.subprocess_e2e
def test_size_hook_splits_approved_tree_and_rolls_back_later_rejection(tmp_path: Path) -> None:
    from ralph.git.operations import write_tree
    from ralph.pipeline.events import CommitHookRejected

    repo = _init_test_git_repo(tmp_path)
    hook = Path(repo.git_dir) / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(
        "#!/bin/sh\n"
        "set -e\n"
        "files=$(git diff --cached --name-only | grep -cv '\\.import$' || true)\n"
        "lines=$(git diff --cached --numstat | awk '{n += $1 + $2} END {print n+0}')\n"
        'if [ "$files" -gt 1 ] || [ "$lines" -gt 2 ]; then\n'
        '  echo "Commit too big: $files files, $lines changed text lines (limits: 1 files, 3 lines)."\n'
        "  exit 1\n"
        "fi\n"
        "if git diff --cached --name-only | grep -q '^a.glb$'; then\n"
        "  git cat-file -e :a.glb.import || exit 1\n"
        "fi\n"
        "if git diff --cached --name-only | grep -q '^a_loader.gd$'; then\n"
        "  git cat-file -e :z_data.gd 2>/dev/null || { echo 'missing preload'; exit 1; }\n"
        "fi\n"
        'if test -f "$(git rev-parse --git-common-dir)/block" && '
        "git diff --cached --name-only | grep -q '^z.txt$'; then\n"
        '  echo "BLOCK: invalid content"\n'
        "  exit 1\n"
        "fi\n",
        encoding="utf-8",
    )
    head = repo.head.commit.hexsha
    hook.chmod(0o755)
    (tmp_path / "initial.txt").write_text("one\ntwo\nthree\nfour\nfive\n", encoding="utf-8")
    (tmp_path / "z.txt").write_text("last\n", encoding="utf-8")
    (tmp_path / "a.glb").write_bytes(b"\x00asset")
    (tmp_path / "a.glb.import").write_text("asset metadata\n", encoding="utf-8")
    (tmp_path / "a_loader.gd").write_text('preload("res://z_data.gd")\n', encoding="utf-8")
    (tmp_path / "z_data.gd").write_text("extends Node\n", encoding="utf-8")
    repo.index.add(["initial.txt", "z.txt", "a.glb", "a.glb.import", "a_loader.gd", "z_data.gd"])
    approved = write_tree(tmp_path)
    message = _create_commit_message_artifact(tmp_path)
    effect = CommitEffect(message_file=str(message), expected_tree_sha=approved)
    (tmp_path / ".git/block").touch()
    rejected = execute_commit_effect(effect, tmp_path, branch="main")
    assert isinstance(rejected, CommitHookRejected)
    assert "BLOCK: invalid content" in rejected.hook_output
    assert repo.head.commit.hexsha == head
    assert write_tree(tmp_path) == approved
    (tmp_path / ".git/block").unlink()
    assert execute_commit_effect(effect, tmp_path, branch="main") == PipelineEvent.COMMIT_SUCCESS
    assert repo.head.commit.tree.hexsha == approved
    assert len(list(repo.iter_commits(f"{head}..HEAD"))) >= 3
    assert not repo.is_dirty(untracked_files=True)


@pytest.mark.subprocess_e2e
def test_size_hook_keeps_mutually_dependent_files_in_one_commit(tmp_path: Path) -> None:
    from ralph.git.operations import write_tree

    repo = _init_test_git_repo(tmp_path)
    hook = Path(repo.git_dir) / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(
        "#!/bin/sh\n"
        "files=$(git diff --cached --name-only | wc -l)\n"
        'if [ "$files" -gt 3 ]; then\n'
        '  echo "Commit too big: $files files, $files changed text lines (limits: 3 files, 10 lines)."\n'
        "  exit 1\n"
        "fi\n"
        "git cat-file -e :b.txt 2>/dev/null; b=$?\n"
        "git cat-file -e :c.txt 2>/dev/null; c=$?\n"
        "git cat-file -e :d.txt 2>/dev/null; d=$?\n"
        'if [ "$b" != "$c" ] || [ "$c" != "$d" ]; then echo "mutual dependency missing"; exit 1; fi\n',
        encoding="utf-8",
    )
    hook.chmod(0o755)
    for path in ("a.txt", "b.txt", "c.txt", "d.txt"):
        (tmp_path / path).write_text("line\n", encoding="utf-8")
    repo.index.add(["a.txt", "b.txt", "c.txt", "d.txt"])
    approved = write_tree(tmp_path)
    message = _create_commit_message_artifact(tmp_path)
    effect = CommitEffect(message_file=str(message), expected_tree_sha=approved)

    assert execute_commit_effect(effect, tmp_path, branch="main") == PipelineEvent.COMMIT_SUCCESS
    assert repo.head.commit.tree.hexsha == approved
    assert not repo.is_dirty(untracked_files=True)


def test_an_unchanged_hook_rejected_tree_fails_only_after_the_no_progress_limit() -> None:
    from ralph.pipeline.events import CommitHookRejected
    from ralph.pipeline.no_progress_reroute import NO_PROGRESS_REROUTE_LIMIT
    from ralph.pipeline.reducer import reduce
    from ralph.pipeline.state import PipelineState

    policy = load_policy(Path(__file__).resolve().parents[1] / "ralph" / "policy" / "defaults")
    rejection = CommitHookRejected(hook_output="BLOCK: unsourced count", tree_sha="a" * 40)
    state = PipelineState(phase="development_commit", previous_phase="development_commit_review")
    for _ in range(NO_PROGRESS_REROUTE_LIMIT):
        state, _ = reduce(state.copy_with(phase="development_commit"), rejection, policy.pipeline)
        assert state.phase == "development"

    changed, _ = reduce(
        state.copy_with(phase="development_commit"),
        CommitHookRejected(hook_output="BLOCK: still unsourced", tree_sha="b" * 40),
        policy.pipeline,
    )
    assert changed.phase == "development"
    stuck, _ = reduce(state.copy_with(phase="development_commit"), rejection, policy.pipeline)
    assert stuck.phase == "failed_terminal"
    assert stuck.last_error is not None
    assert "BLOCK: unsourced count" in stuck.last_error


def test_a_long_hook_output_is_bounded_and_keeps_the_rejection_line() -> None:
    from ralph.git.commit_hook_rejected_error import (
        HOOK_OUTPUT_LIMIT_CHARS,
        CommitHookRejectedError,
    )

    noise = "\n".join(f"checked file {index}" for index in range(3000))
    error = CommitHookRejectedError(f"{noise}\nBLOCK: unsourced count in claims.md\n{noise}")

    assert len(error.hook_output) <= HOOK_OUTPUT_LIMIT_CHARS
    assert "BLOCK: unsourced count in claims.md" in error.hook_output
    assert "BLOCK: unsourced count in claims.md" in str(error)
