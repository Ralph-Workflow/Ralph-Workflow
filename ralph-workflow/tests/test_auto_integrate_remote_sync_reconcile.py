from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest

from ralph.git import remote_push as remote_push_module
from ralph.pipeline import auto_integrate_remote_reconcile as remote_reconcile
from ralph.pipeline import auto_integrate_remote_sync as remote_sync
from ralph.pipeline.auto_integrate_remote_sync import (
    REMOTE_PUSH_REJECTED,
    REMOTE_PUSHED,
    reconcile_after_rejected_push,
)
from ralph.pipeline.auto_integrate_sync import (
    REFRESH_LOCAL_FLEET,
    REFRESH_UNREACHABLE,
)
from ralph.pipeline.rebase_state import RebaseState
from ralph.pipeline.resolution_outcome import ResolvedOutcome, UnknownOutcome
from ralph.policy.loader import load_policy
from ralph.workspace.scope import resolve_workspace_scope

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_auto_rebase_resolver_uses_target_workspace_context": (
        "the rebase resolver hands a resolved conflict over to the folder of the run, so it gets "
        "the caller's real workspace scope instead of an empty object; every assertion is unchanged"
    ),
    "test_auto_rebase_round_trip_leaves_caller_unchanged_on_success": (
        "the rebase resolver hands a resolved conflict over to the folder of the run, so it gets "
        "the caller's real workspace scope instead of an empty object; every assertion is unchanged"
    ),
    "test_auto_rebase_round_trip_leaves_caller_unchanged_on_pipeline_exception": (
        "the rebase resolver hands a resolved conflict over to the folder of the run, so it gets "
        "the caller's real workspace scope instead of an empty object; every assertion is unchanged"
    ),
}

_STOP_CAP = 10


class _StubSmokePipelineDeps:
    recovery_clock = None
    policy_bundle = None
    ledger = None
    unavailability_store = None


if TYPE_CHECKING:
    from ralph.policy.models import PolicyBundle


@pytest.fixture(autouse=True)
def initiating_feature_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(remote_reconcile, "get_head_sha", lambda _root: "completed-feature")
    monkeypatch.setattr(remote_reconcile, "branch_sha", lambda _root, _ref: "before")


def _config(**overrides: object):
    from ralph.config.models import UnifiedConfig

    base: dict[str, object] = {
        "general": {
            "auto_integrate_remote_enabled": True,
            "auto_integrate_remote": "origin",
        },
    }
    conflict_resolution = overrides.pop("conflict_resolution", None)
    base["general"].update(overrides)
    if conflict_resolution is not None:
        base["conflict_resolution"] = conflict_resolution
    return UnifiedConfig.model_validate(base)


def _record() -> RebaseState:
    return RebaseState(
        last_action="rebased",
        last_target="main",
        fast_forwarded=True,
    )


def test_successful_push_after_one_reconcile_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ralph.pipeline import auto_integrate_remote_sync as mod

    refresh_calls: list[int] = []
    outcomes = ["push of main to origin failed: non-fast-forward", "pushed main to origin"]

    def fake_refresh(*a: object, **kw: object) -> str:
        refresh_calls.append(1)
        return REFRESH_LOCAL_FLEET

    monkeypatch.setattr(mod, "refresh_target_from_remote", fake_refresh)

    push_calls: list[str] = []
    outcome_iter = iter(outcomes)

    def fake_push(*a: object, **kw: object) -> str:
        summary = next(outcome_iter)
        push_calls.append(summary)
        return summary

    monkeypatch.setattr(remote_push_module, "push_branch_to_single_remote", fake_push)
    config = _config()
    record = _record()
    out = reconcile_after_rejected_push(config, Path("/repo"), "main", record)
    assert out.last_remote_sync == REMOTE_PUSHED
    assert len(push_calls) == 2


def test_run_keeps_going_after_per_seam_exhaustion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ralph.pipeline import auto_integrate_remote_sync as mod

    monkeypatch.setattr(mod, "refresh_target_from_remote", lambda *a, **kw: REFRESH_LOCAL_FLEET)

    def fake_push(*a: object, **kw: object) -> str:
        return "push of main to origin failed: non-fast-forward"

    monkeypatch.setattr(remote_push_module, "push_branch_to_single_remote", fake_push)
    config = _config()
    record = _record()
    out = reconcile_after_rejected_push(config, Path("/repo"), "main", record)
    assert out.last_remote_sync == REMOTE_PUSH_REJECTED


def test_per_seam_cap_is_three_attempts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ralph.pipeline import auto_integrate_remote_sync as mod

    monkeypatch.setattr(mod, "refresh_target_from_remote", lambda *a, **kw: REFRESH_LOCAL_FLEET)

    push_attempts: list[int] = []

    def fake_push(*a: object, **kw: object) -> str:
        push_attempts.append(len(push_attempts) + 1)
        return "push of main to origin failed: non-fast-forward"

    monkeypatch.setattr(remote_push_module, "push_branch_to_single_remote", fake_push)
    config = _config()
    record = _record()
    reconcile_after_rejected_push(config, Path("/repo"), "main", record)
    assert len(push_attempts) == 3


def test_unreachable_remote_does_not_attempt_push(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ralph.pipeline import auto_integrate_remote_sync as mod

    def fake_refresh(*a: object, **kw: object) -> str:
        return REFRESH_UNREACHABLE

    monkeypatch.setattr(mod, "refresh_target_from_remote", fake_refresh)

    push_calls: list[int] = []

    def fake_push(*a: object, **kw: object) -> str:
        push_calls.append(1)
        return "pushed"

    monkeypatch.setattr(remote_push_module, "push_branch_to_single_remote", fake_push)
    config = _config()
    record = _record()
    out = reconcile_after_rejected_push(config, Path("/repo"), "main", record)
    assert push_calls == []
    assert out.last_remote_sync == remote_sync.REMOTE_REMOTE_UNREACHABLE
    assert out.last_push_status == remote_push_module.PushStatus.UNREACHABLE.value


def test_rejected_push_passes_resolver_to_target_reconciliation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ralph.pipeline import auto_integrate_remote_sync as mod
    from ralph.pipeline.auto_integrate_sync import REFRESH_DIVERGED

    monkeypatch.setattr(mod, "refresh_target_from_remote", lambda *_a, **_kw: REFRESH_DIVERGED)

    def resolver(*_args: object) -> bool:
        return True

    received: list[object | None] = []
    monkeypatch.setattr(
        remote_reconcile,
        "reconcile_target_onto_remote",
        lambda *_a, **kwargs: (
            received.append(kwargs.get("rebase_stop_resolver"))
            or remote_reconcile.ReconciliationOutcome(False, "blocked")
        ),
    )

    reconcile_after_rejected_push(
        _config(), Path("/repo"), "main", _record(), rebase_stop_resolver=resolver
    )

    assert received == [resolver]


def test_rejected_push_regression_cleanly_aborted_reconcile_retains_publish_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ralph.pipeline import auto_integrate_remote_sync as mod
    from ralph.pipeline.auto_integrate_sync import REFRESH_DIVERGED

    monkeypatch.setattr(mod, "refresh_target_from_remote", lambda *_a, **_kw: REFRESH_DIVERGED)
    monkeypatch.setattr(
        remote_reconcile,
        "reconcile_target_onto_remote",
        lambda *_a, **_kw: remote_reconcile.ReconciliationOutcome(
            False, "cleanly aborted conflict", cleanly_aborted=True
        ),
    )

    result = reconcile_after_rejected_push(_config(), Path("/repo"), "main", _record())

    assert result.last_remote_sync == REMOTE_PUSH_REJECTED
    assert result.last_push_status == remote_push_module.PushStatus.NON_FAST_FORWARD.value


def test_rejected_push_honors_target_reclaim_opt_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ralph.pipeline import auto_integrate_remote_sync as mod
    from ralph.pipeline.auto_integrate_sync import REFRESH_DIVERGED

    monkeypatch.setattr(mod, "refresh_target_from_remote", lambda *_a, **_kw: REFRESH_DIVERGED)
    received: list[bool] = []
    monkeypatch.setattr(
        remote_reconcile,
        "reconcile_target_onto_remote",
        lambda *_a, **kwargs: (
            received.append(kwargs["reclaim_target_worktree"])
            or remote_reconcile.ReconciliationOutcome(False, "blocked")
        ),
    )

    result = reconcile_after_rejected_push(
        _config(auto_integrate_reclaim_target_worktree=False),
        Path("/repo"),
        "main",
        _record(),
    )

    assert received == [False]
    assert result.last_remote_sync == remote_sync.REMOTE_PULL_FAILED


@pytest.mark.usefixtures("no_open_operation")
def test_target_reconciliation_regression_aborts_owner_rebase_after_conflict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ralph.git.rebase.rebase import RebaseConflicts

    owner = Path("/target-owner")
    monkeypatch.setattr(remote_reconcile, "_reconciliation_owner", lambda *_a: owner)
    monkeypatch.setattr(
        remote_reconcile,
        "_reconciliation_preconditions",
        lambda *_a, **_kw: (owner, "before", None),
    )
    monkeypatch.setattr(
        remote_reconcile, "current_rebase_identity", lambda _root: ("before", "before")
    )
    monkeypatch.setattr(remote_reconcile, "write_record", lambda *_a: None)
    monkeypatch.setattr(
        remote_reconcile, "rebase_onto", lambda *_a, **_kw: RebaseConflicts("conflict")
    )
    states = iter((True, False))
    monkeypatch.setattr(remote_reconcile, "rebase_in_progress", lambda *_a: next(states, False))
    monkeypatch.setattr(remote_reconcile, "abort_rebase_discarding_progress", lambda _root: None)
    monkeypatch.setattr(remote_reconcile, "branch_sha", lambda *_a: "before")
    monkeypatch.setattr(remote_reconcile, "clear_record", lambda *_a: None)
    success, reason = remote_reconcile.reconcile_target_onto_remote(Path("/repo"), "main", "origin")

    assert success is False
    assert "conflicted" in reason


@pytest.mark.usefixtures("no_open_operation")
def test_target_reconciliation_regression_abort_restores_without_destructive_reset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ralph.git.rebase.rebase import RebaseConflicts

    owner = Path("/target-owner")
    monkeypatch.setattr(remote_reconcile, "_reconciliation_owner", lambda *_a: owner)
    monkeypatch.setattr(
        remote_reconcile,
        "_reconciliation_preconditions",
        lambda *_a, **_kw: (owner, "before", None),
    )
    monkeypatch.setattr(remote_reconcile, "write_record", lambda *_a: None)
    monkeypatch.setattr(
        remote_reconcile, "rebase_onto", lambda *_a, **_kw: RebaseConflicts("conflict")
    )
    states = iter((True, False))
    monkeypatch.setattr(remote_reconcile, "rebase_in_progress", lambda *_a: next(states, False))
    monkeypatch.setattr(remote_reconcile, "abort_rebase_discarding_progress", lambda _root: None)
    monkeypatch.setattr(remote_reconcile, "branch_sha", lambda *_a: "before")
    cleared: list[bool] = []
    monkeypatch.setattr(remote_reconcile, "clear_record", lambda *_a: cleared.append(True))
    success, reason = remote_reconcile.reconcile_target_onto_remote(Path("/repo"), "main", "origin")

    assert success is False
    assert "retained for recovery" not in reason
    assert cleared == [True]


@pytest.mark.usefixtures("no_open_operation")
def test_target_reconciliation_regression_success_cleanup_failure_is_retained(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ralph.git.rebase.rebase import RebaseSuccess

    owner = Path("/target-owner")
    monkeypatch.setattr(remote_reconcile, "_reconciliation_owner", lambda *_a: owner)
    monkeypatch.setattr(
        remote_reconcile,
        "_reconciliation_preconditions",
        lambda *_a, **_kw: (owner, "before", None),
    )
    monkeypatch.setattr(remote_reconcile, "write_record", lambda *_a: None)
    monkeypatch.setattr(remote_reconcile, "rebase_onto", lambda *_a, **_kw: RebaseSuccess())
    monkeypatch.setattr(remote_reconcile, "rebase_in_progress", lambda *_a: False)
    monkeypatch.setattr(
        remote_reconcile,
        "clear_record",
        lambda *_a: (_ for _ in ()).throw(OSError("record cleanup failed")),
    )

    outcome = remote_reconcile.reconcile_target_onto_remote(Path("/repo"), "main", "origin")

    assert outcome.reconciled is False
    assert outcome.cleanly_aborted is False
    assert "retained for recovery" in outcome.reason
    assert "record cleanup failed" in outcome.reason


@pytest.mark.usefixtures("no_open_operation")
def test_target_reconciliation_regression_success_requires_no_active_rebase(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ralph.git.rebase.rebase import RebaseSuccess

    owner = Path("/target-owner")
    monkeypatch.setattr(remote_reconcile, "_reconciliation_owner", lambda *_a: owner)
    monkeypatch.setattr(
        remote_reconcile,
        "_reconciliation_preconditions",
        lambda *_a, **_kw: (owner, "before", None),
    )
    monkeypatch.setattr(
        remote_reconcile, "current_rebase_identity", lambda _root: ("before", "before")
    )
    monkeypatch.setattr(remote_reconcile, "write_record", lambda *_a: None)
    monkeypatch.setattr(remote_reconcile, "rebase_onto", lambda *_a, **_kw: RebaseSuccess())
    states = iter((True, True, True, False))
    monkeypatch.setattr(remote_reconcile, "rebase_in_progress", lambda *_a: next(states, False))
    aborts: list[bool] = []
    monkeypatch.setattr(
        remote_reconcile, "abort_rebase_discarding_progress", lambda _root: aborts.append(True)
    )
    monkeypatch.setattr(remote_reconcile, "branch_sha", lambda *_a: "before")
    monkeypatch.setattr(remote_reconcile, "clear_record", lambda *_a: None)

    outcome = remote_reconcile.reconcile_target_onto_remote(Path("/repo"), "main", "origin")

    assert outcome.reconciled is False
    assert outcome.cleanly_aborted is True
    assert aborts == [True]


@pytest.mark.usefixtures("no_open_operation")
def test_target_reconciliation_regression_clear_record_failure_is_retained(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ralph.git.rebase.rebase import RebaseConflicts

    owner = Path("/target-owner")
    monkeypatch.setattr(remote_reconcile, "_reconciliation_owner", lambda *_a: owner)
    monkeypatch.setattr(
        remote_reconcile,
        "_reconciliation_preconditions",
        lambda *_a, **_kw: (owner, "before", None),
    )
    monkeypatch.setattr(remote_reconcile, "write_record", lambda *_a: None)
    monkeypatch.setattr(
        remote_reconcile, "rebase_onto", lambda *_a, **_kw: RebaseConflicts("conflict")
    )
    states = iter((True, False))
    monkeypatch.setattr(remote_reconcile, "rebase_in_progress", lambda *_a: next(states, False))
    monkeypatch.setattr(remote_reconcile, "abort_rebase_discarding_progress", lambda _root: None)
    monkeypatch.setattr(remote_reconcile, "branch_sha", lambda *_a: "before")
    monkeypatch.setattr(
        remote_reconcile,
        "clear_record",
        lambda *_a: (_ for _ in ()).throw(OSError("record cleanup failed")),
    )

    success, reason = remote_reconcile.reconcile_target_onto_remote(Path("/repo"), "main", "origin")

    assert success is False
    assert "retained for recovery" in reason
    assert "record cleanup failed" in reason


@pytest.mark.usefixtures("no_open_operation")
def test_target_reconciliation_regression_record_write_failure_is_deferred(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = Path("/target-owner")
    monkeypatch.setattr(remote_reconcile, "_reconciliation_owner", lambda *_a: owner)
    monkeypatch.setattr(
        remote_reconcile,
        "_reconciliation_preconditions",
        lambda *_a, **_kw: (owner, "before", None),
    )
    monkeypatch.setattr(
        remote_reconcile,
        "write_record",
        lambda *_a: (_ for _ in ()).throw(OSError("record unavailable")),
    )
    rebase_calls: list[object] = []
    monkeypatch.setattr(
        remote_reconcile,
        "rebase_onto",
        lambda *_a, **_kw: rebase_calls.append(True),
    )

    success, reason = remote_reconcile.reconcile_target_onto_remote(Path("/repo"), "main", "origin")

    assert success is False
    assert "recovery record" in reason
    assert rebase_calls == []


@pytest.mark.usefixtures("no_open_operation")
def test_target_reconciliation_regression_precondition_probe_failure_is_deferred(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(remote_reconcile, "find_main_worktree_root", lambda *_args: Path("/main"))
    monkeypatch.setattr(
        remote_reconcile, "worktree_lookup", lambda *_args: ("found", Path("/owner"))
    )
    monkeypatch.setattr(
        remote_reconcile,
        "is_repo_clean",
        lambda *_args: (_ for _ in ()).throw(OSError("status unavailable")),
    )

    success, reason = remote_reconcile.reconcile_target_onto_remote(Path("/repo"), "main", "origin")

    assert success is False
    assert "unavailable" in reason


@pytest.mark.usefixtures("no_open_operation")
def test_target_reconciliation_regression_worktree_lookup_failure_is_deferred(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        remote_reconcile,
        "find_main_worktree_root",
        lambda *_args: (_ for _ in ()).throw(OSError("worktree query failed")),
    )

    success, reason = remote_reconcile.reconcile_target_onto_remote(Path("/repo"), "main", "origin")

    assert success is False
    assert "unavailable" in reason


@pytest.mark.usefixtures("no_open_operation")
def test_target_reconciliation_regression_retains_record_when_abort_cannot_restore_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ralph.git.rebase.rebase import RebaseConflicts

    owner = Path("/target-owner")
    monkeypatch.setattr(remote_reconcile, "_reconciliation_owner", lambda *_a: owner)
    monkeypatch.setattr(
        remote_reconcile,
        "_reconciliation_preconditions",
        lambda *_a, **_kw: (owner, "before", None),
    )
    monkeypatch.setattr(remote_reconcile, "write_record", lambda *_a: None)
    monkeypatch.setattr(
        remote_reconcile, "rebase_onto", lambda *_a, **_kw: RebaseConflicts("conflict")
    )
    states = iter((True, False))
    monkeypatch.setattr(remote_reconcile, "rebase_in_progress", lambda *_a: next(states, False))
    monkeypatch.setattr(remote_reconcile, "abort_rebase_discarding_progress", lambda _root: None)
    monkeypatch.setattr(remote_reconcile, "branch_sha", lambda *_a: "moved")
    cleared: list[bool] = []
    monkeypatch.setattr(remote_reconcile, "clear_record", lambda *_a: cleared.append(True))
    success, reason = remote_reconcile.reconcile_target_onto_remote(Path("/repo"), "main", "origin")

    assert success is False
    assert "retained for recovery" in reason
    assert cleared == []


@pytest.mark.usefixtures("no_open_operation")
def test_conflict_resolution_regression_remote_reconcile_accepts_sealed_resolver_outcome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ralph.git.rebase.rebase import RebaseConflicts

    owner = Path("/target-owner")
    monkeypatch.setattr(remote_reconcile, "_reconciliation_owner", lambda *_a: owner)
    monkeypatch.setattr(
        remote_reconcile,
        "_reconciliation_preconditions",
        lambda *_a, **_kw: (owner, "before", None),
    )
    monkeypatch.setattr(remote_reconcile, "write_record", lambda *_a: None)
    monkeypatch.setattr(
        remote_reconcile, "current_rebase_identity", lambda _root: ("before", "before")
    )
    monkeypatch.setattr(
        remote_reconcile, "rebase_onto", lambda *_a, **_kw: RebaseConflicts("conflict")
    )
    states = iter((True, False))
    monkeypatch.setattr(remote_reconcile, "rebase_in_progress", lambda *_a: next(states, False))
    monkeypatch.setattr(
        remote_reconcile,
        "resolve_rebase_in_progress",
        lambda root, target, resolver, *, session: resolver(root, target, object()),
    )
    monkeypatch.setattr(remote_reconcile, "clear_record", lambda *_a: None)

    config = _config()
    outcome = remote_reconcile.reconcile_target_onto_remote(
        Path("/repo"),
        "main",
        "origin",
        rebase_stop_resolver=lambda *_a: ResolvedOutcome(),
        conflict_resolution_config=config,
    )

    assert outcome.reconciled is True


@pytest.mark.usefixtures("no_open_operation")
def test_target_reconciliation_offers_rebase_stop_resolver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ralph.git.rebase.rebase import RebaseConflicts

    owner = Path("/target-owner")
    monkeypatch.setattr(remote_reconcile, "_reconciliation_owner", lambda *_a: owner)
    monkeypatch.setattr(
        remote_reconcile,
        "_reconciliation_preconditions",
        lambda *_a, **_kw: (owner, "before", None),
    )
    monkeypatch.setattr(remote_reconcile, "write_record", lambda *_a: None)
    monkeypatch.setattr(
        remote_reconcile, "current_rebase_identity", lambda _root: ("before", "before")
    )
    monkeypatch.setattr(
        remote_reconcile, "rebase_onto", lambda *_a, **_kw: RebaseConflicts("conflict")
    )
    states = iter((True, False))
    monkeypatch.setattr(remote_reconcile, "rebase_in_progress", lambda *_a: next(states, False))
    monkeypatch.setattr(
        remote_reconcile,
        "resolve_rebase_in_progress",
        lambda root, target, resolver, *, session=None: resolver(root, target, object()),
    )

    calls: list[tuple[Path, str]] = []

    def resolver(root: Path, target: str, _stop: object) -> ResolvedOutcome:
        calls.append((root, target))
        return ResolvedOutcome()

    outcome = remote_reconcile.reconcile_target_onto_remote(
        Path("/repo"), "main", "origin", rebase_stop_resolver=resolver
    )
    assert calls == [(owner, "origin/main")]
    assert outcome.reconciled is True


@pytest.mark.usefixtures("no_open_operation")
def test_target_reconciliation_regression_resolver_success_requires_finished_rebase(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ralph.git.rebase.rebase import RebaseConflicts

    owner = Path("/target-owner")
    monkeypatch.setattr(remote_reconcile, "_reconciliation_owner", lambda *_a: owner)
    monkeypatch.setattr(
        remote_reconcile,
        "_reconciliation_preconditions",
        lambda *_a, **_kw: (owner, "before", None),
    )
    monkeypatch.setattr(remote_reconcile, "write_record", lambda *_a: None)
    monkeypatch.setattr(
        remote_reconcile, "current_rebase_identity", lambda _root: ("before", "before")
    )
    monkeypatch.setattr(
        remote_reconcile, "rebase_onto", lambda *_a, **_kw: RebaseConflicts("conflict")
    )
    states = iter((True, True, True, False))
    monkeypatch.setattr(remote_reconcile, "rebase_in_progress", lambda *_a: next(states, False))
    aborts: list[bool] = []
    monkeypatch.setattr(
        remote_reconcile, "abort_rebase_discarding_progress", lambda _root: aborts.append(True)
    )
    monkeypatch.setattr(remote_reconcile, "branch_sha", lambda *_a: "before")
    monkeypatch.setattr(remote_reconcile, "clear_record", lambda *_a: None)

    outcome = remote_reconcile.reconcile_target_onto_remote(
        Path("/repo"),
        "main",
        "origin",
        rebase_stop_resolver=lambda *_a: ResolvedOutcome(),
    )

    assert outcome.reconciled is False
    assert outcome.cleanly_aborted is False
    assert aborts == []
    assert "retained for recovery" in outcome.reason


def test_rejected_push_reintegrates_feature_before_repush(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ralph.pipeline import auto_integrate_remote_sync as mod

    events: list[str] = []
    monkeypatch.setattr(
        mod,
        "refresh_target_from_remote",
        lambda *_a, **_kw: events.append("fetch") or REFRESH_LOCAL_FLEET,
    )
    monkeypatch.setattr(
        remote_push_module,
        "push_branch_to_single_remote",
        lambda *_a, **_kw: events.append("push") or "pushed main to origin",
    )

    def integrate(*_a: object, **_kw: object) -> bool:
        events.append("feature integration")
        return True

    record = _record()
    mod.reconcile_after_rejected_push(
        _config(), Path("/repo"), "main", record, reintegrate=integrate
    )
    assert events == ["fetch", "feature integration", "push"]


def test_disabled_remote_sync_skips_reconcile() -> None:
    from ralph.config.models import UnifiedConfig

    cfg = UnifiedConfig.model_validate(
        {
            "general": {
                "auto_integrate_remote_enabled": False,
                "auto_integrate_remote": "origin",
            },
        },
    )
    record = _record()
    out = reconcile_after_rejected_push(cfg, Path("/repo"), "main", record)
    assert out is not None


class TestAutoRebaseWorkspaceContextEndToEnd:
    @staticmethod
    def _seed_workspace(root: Path, *, prompt: str) -> None:
        agent_dir = root / ".agent"
        agent_dir.mkdir(parents=True, exist_ok=True)
        (root / "PROMPT.md").write_text(prompt, encoding="utf-8")
        (agent_dir / "ralph-workflow.toml").write_text("[general]\n", encoding="utf-8")

    @staticmethod
    def _install_workspace_seams(monkeypatch: pytest.MonkeyPatch, *workspace_roots: Path) -> None:

        canonical = {p.resolve(): p.resolve() for p in workspace_roots}

        def _find_root(candidate: Path) -> Path:
            resolved_candidate = candidate.resolve()
            for ws_root in canonical.values():
                if resolved_candidate == ws_root or ws_root in resolved_candidate.parents:
                    return ws_root
            return resolved_candidate

        monkeypatch.setattr("ralph.workspace.scope.find_repo_root", _find_root)
        monkeypatch.setattr("ralph.workspace.scope.find_main_worktree_root", _find_root)

    def test_auto_rebase_resolver_uses_target_workspace_context(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        from ralph.pipeline import auto_integrate_agent as resolver_module
        from ralph.pipeline.conflict_resolution.rebase_loop import RebaseStop

        caller = tmp_path / "caller"
        target = tmp_path / "target"
        caller.mkdir()
        target.mkdir()
        self._seed_workspace(caller, prompt="CALLER PROMPT")
        self._seed_workspace(target, prompt="TARGET PROMPT")
        self._install_workspace_seams(monkeypatch, caller, target)

        observations: dict[str, object] = {}

        def _record_pipeline(
            *,
            root: Path,
            target: str,
            stop: RebaseStop,
            config: object,
            pipeline_deps: object,
            workspace_scope: object,
            policy_bundle: object,
            display: object,
            display_context: object,
            deadline: float | None = None,
            invoke: object = None,
            clock: object = None,
        ) -> ResolvedOutcome:
            observations["root"] = root
            observations["target"] = target
            observations["stop"] = stop
            observations["config"] = config
            observations["workspace_scope"] = workspace_scope
            observations["policy_bundle"] = policy_bundle
            observations["prompt_bytes"] = (workspace_scope.root / "PROMPT.md").read_bytes()
            return ResolvedOutcome()

        monkeypatch.setattr(
            resolver_module, "run_rebase_conflict_resolution_outcome", _record_pipeline
        )

        resolver = resolver_module.build_agent_rebase_stop_resolver(
            policy_bundle=_load_default_policy_bundle(),
            registry=_registry_with_chain_agent(),
            display=MagicMock(),
            config=_config(),
            pipeline_deps=_StubSmokePipelineDeps(),
            workspace_scope=resolve_workspace_scope(caller),
        )
        stop = RebaseStop(
            sha="abc1234",
            subject="feat: alpha",
            conflicted_files=("src/alpha.py",),
            stop_index=1,
            stop_cap=_STOP_CAP,
        )

        assert isinstance(resolver(target, "main", stop), ResolvedOutcome)

        assert observations["root"] == target
        assert observations["target"] == "main"
        assert observations["stop"] is stop
        assert observations["workspace_scope"].root == target.resolve()
        assert observations["prompt_bytes"] == (target / "PROMPT.md").read_bytes()
        assert observations["prompt_bytes"] != (caller / "PROMPT.md").read_bytes()

    def test_auto_rebase_round_trip_leaves_caller_unchanged_on_success(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        from ralph.pipeline import auto_integrate_agent as resolver_module
        from ralph.pipeline.conflict_resolution.rebase_loop import RebaseStop

        caller = tmp_path / "caller"
        target = tmp_path / "target"
        caller.mkdir()
        target.mkdir()
        self._seed_workspace(caller, prompt="CALLER PROMPT")
        self._seed_workspace(target, prompt="TARGET PROMPT")
        self._install_workspace_seams(monkeypatch, caller, target)

        monkeypatch.setattr(
            resolver_module,
            "run_rebase_conflict_resolution_outcome",
            lambda **_kwargs: ResolvedOutcome(),
        )

        caller_proxies = _caller_proxies(caller)

        resolver = resolver_module.build_agent_rebase_stop_resolver(
            policy_bundle=_load_default_policy_bundle(),
            registry=_registry_with_chain_agent(),
            display=MagicMock(),
            config=_config(),
            pipeline_deps=_StubSmokePipelineDeps(),
            workspace_scope=resolve_workspace_scope(caller),
        )
        stop = RebaseStop(
            sha="abc1234",
            subject="feat: alpha",
            conflicted_files=("src/alpha.py",),
            stop_index=1,
            stop_cap=_STOP_CAP,
        )

        before = _snapshot_caller(caller)
        outcome = resolver(target, "main", stop)
        after = _snapshot_caller(caller)

        assert isinstance(outcome, ResolvedOutcome)
        assert after == before
        assert caller_proxies["scope"].root == caller.resolve()

    def test_auto_rebase_round_trip_leaves_caller_unchanged_on_pipeline_exception(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        from ralph.pipeline import auto_integrate_agent as resolver_module
        from ralph.pipeline.conflict_resolution.rebase_loop import RebaseStop

        caller = tmp_path / "caller"
        target = tmp_path / "target"
        caller.mkdir()
        target.mkdir()
        self._seed_workspace(caller, prompt="CALLER PROMPT")
        self._seed_workspace(target, prompt="TARGET PROMPT")
        self._install_workspace_seams(monkeypatch, caller, target)

        def _explode(**_kwargs: object) -> bool:
            raise RuntimeError("pipeline exploded")

        monkeypatch.setattr(resolver_module, "run_rebase_conflict_resolution_outcome", _explode)

        resolver = resolver_module.build_agent_rebase_stop_resolver(
            policy_bundle=_load_default_policy_bundle(),
            registry=_registry_with_chain_agent(),
            display=MagicMock(),
            config=_config(),
            pipeline_deps=_StubSmokePipelineDeps(),
            workspace_scope=resolve_workspace_scope(caller),
        )
        stop = RebaseStop(
            sha="abc1234",
            subject="feat: alpha",
            conflicted_files=("src/alpha.py",),
            stop_index=1,
            stop_cap=_STOP_CAP,
        )

        before = _snapshot_caller(caller)
        outcome = resolver(target, "main", stop)
        after = _snapshot_caller(caller)

        assert isinstance(outcome, UnknownOutcome)
        assert isinstance(outcome.error, RuntimeError)
        assert str(outcome.error) == "pipeline exploded"
        assert after == before


def _load_default_policy_bundle() -> PolicyBundle:
    defaults_dir = Path(__file__).resolve().parents[1] / "ralph" / "policy" / "defaults"
    return load_policy(defaults_dir)


def _registry_with_chain_agent() -> object:
    from ralph.agents.registry import AgentRegistry
    from ralph.config.models import UnifiedConfig

    return AgentRegistry.from_config(UnifiedConfig.model_validate({"general": {}}))


def _caller_proxies(caller: Path) -> dict[str, object]:
    from ralph.agents.registry import AgentRegistry
    from ralph.config.loader import load_config
    from ralph.mcp.session_plan import resolve_effective_session_mcp_plan
    from ralph.policy.loader import load_policy_for_workspace_scope

    scope = resolve_workspace_scope(caller)
    config = load_config(workspace_scope=scope)
    policy = load_policy_for_workspace_scope(scope, config=config)
    registry = AgentRegistry.from_config(config)
    mcp_plan = resolve_effective_session_mcp_plan(scope.root)
    return {
        "scope": scope,
        "config": config,
        "policy": policy,
        "registry": registry,
        "mcp_plan": mcp_plan,
        "prompt_bytes": (scope.root / "PROMPT.md").read_bytes(),
    }


def _snapshot_caller(caller: Path) -> dict[str, object]:
    proxies = _caller_proxies(caller)
    return {
        "prompt_bytes": proxies["prompt_bytes"],
        "scope_root": proxies["scope"].root,
        "config": proxies["config"].model_dump_json(),
        "policy": proxies["policy"].model_dump_json(),
        "registry_names": sorted(proxies["registry"].agents.keys()),
        "mcp_plan": proxies["mcp_plan"],
    }
