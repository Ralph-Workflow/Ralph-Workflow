from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from ralph.config.models import UnifiedConfig
from ralph.git.branch_relation import BranchRelation
from ralph.phases.commit_review import CommitReviewApproved
from ralph.pipeline import run_loop
from ralph.pipeline.reducer import reduce
from ralph.pipeline.state import PipelineState
from ralph.policy.models import PhaseDefinition, PhaseTransition, PipelinePolicy
from ralph.workspace.scope import WorkspaceScope

if TYPE_CHECKING:
    from pathlib import Path


RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_leftover_work_is_kept_for_planning_when_the_branch_is_behind": "waiting right after the commit made planning open the same commit route again without end, reproduced with real git; the decision whether planning may begin now belongs to the planning start, and its protection while the branch relation is unknown or a git operation is open is pinned with real git in tests/test_work_left_by_a_commit_does_not_repeat_the_commit.py",
}


class _WaitedError(Exception):
    pass


def _policy() -> PipelinePolicy:
    return PipelinePolicy(
        entry_phase="planning",
        phases={
            "planning": PhaseDefinition(
                drain="planning", transitions=PhaseTransition(on_success="complete")
            ),
            "tidy": PhaseDefinition(
                drain="commit",
                role="commit_review",
                transitions=PhaseTransition(on_success="package"),
            ),
            "package": PhaseDefinition(
                drain="commit", role="commit", transitions=PhaseTransition(on_success="complete")
            ),
        },
    )


def _context(root: Path, *, synchronize: bool) -> run_loop.LoopContext:
    def sleep(_delay: float) -> None:
        raise _WaitedError

    return cast(
        "run_loop.LoopContext",
        SimpleNamespace(
            policy_bundle=SimpleNamespace(pipeline=_policy()),
            config=UnifiedConfig.model_validate(
                {
                    "general": {
                        "auto_integrate_enabled": synchronize,
                        "auto_integrate_target": "main",
                    }
                }
            ),
            workspace_scope=WorkspaceScope(root),
            active_display=SimpleNamespace(),
            latest_state=[],
            sleep=sleep,
            controller=None,
        ),
    )


def _finish_a_commit_that_left_work_behind(ctx: run_loop.LoopContext) -> PipelineState:
    committing = PipelineState(phase="package", integration_commit_resume_phase="planning")
    resumed = run_loop.resume_planning_after_commit(
        committing.copy_with(phase="complete"), ctx, committing
    )
    assert isinstance(resumed, PipelineState)
    return resumed


@pytest.fixture(autouse=True)
def _work_is_always_pending(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ralph.git.operations.has_uncommitted_changes", lambda _root: True)
    monkeypatch.setattr("ralph.pipeline.effect_router.is_empty_commit_phase", lambda _root: False)


def test_planning_continues_after_one_commit_pass_that_leaves_work_behind(tmp_path: Path) -> None:
    ctx = _context(tmp_path, synchronize=False)

    resumed = _finish_a_commit_that_left_work_behind(ctx)

    assert resumed.phase == "planning"
    assert run_loop.route_planning_commit(resumed, ctx, already_synced=True).phase == "planning"


def test_leftover_work_is_kept_for_planning_when_the_branch_is_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr("ralph.git.merge.observe_branch_sha", lambda *_args: ("a" * 40, True))
    monkeypatch.setattr(
        "ralph.git.branch_relation.branch_relation", lambda *_args: BranchRelation.DIVERGED
    )

    resumed = _finish_a_commit_that_left_work_behind(_context(tmp_path, synchronize=True))

    assert resumed.phase == "planning"
    assert resumed.uncommitted_work_kept


def test_the_next_approved_commit_review_restores_the_commit_before_planning() -> None:
    state = PipelineState(phase="tidy", uncommitted_work_kept=True)

    approved, _effects = reduce(state, CommitReviewApproved(tree_sha="a" * 40), _policy())

    assert approved.uncommitted_work_kept is False
