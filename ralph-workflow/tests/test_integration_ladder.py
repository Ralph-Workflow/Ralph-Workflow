from __future__ import annotations

from pathlib import Path

import pytest

from ralph.pipeline.integration_actions import Clock
from ralph.pipeline.integration_decision import (
    CLEANUP_LADDER_ORDER,
    CleanupLadderRung,
    NextAction,
)
from ralph.pipeline.integration_ladder import (
    EnvironmentProbe,
    FileQuarantine,
    FollowResult,
    GitPlumbing,
    LadderStepResult,
    adapt_environment_and_retry,
    follow_the_target,
    ladder_charge_count,
    preserve_via_temp_index,
    quarantine_and_restore,
    record_salvage_attempt,
    resume_rung,
    run_ladder_rung,
)
from ralph.pipeline.integration_observation import InProgressKind
from ralph.pipeline.integration_owner import (
    IntegrationOwnerDecision,
    ladder_rung_for_action,
    project_integration_action,
)
from tests._fake_git_clock import FakeClock
from tests._integration_ladder_fakes import (
    _evidence,
    _FakeEnvProbe,
    _FakePlumbing,
    _FakeQuarantineFs,
    _ledger,
    _observe_into,
    _record,
)

pytestmark = pytest.mark.timeout_seconds(30)

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_rung4": (
        "rung 4 rebuilt on the bare target and reset the original folder to it, which dropped a "
        "branch's own commits and its uncommitted changes on two live runs; it no longer builds, "
        "carries or lands anything and only fast-forwards a clean folder whose commits the target "
        "already has, so the tests of the removed steps give way to one test per answer"
    ),
    "test_rung5": (
        "making room deleted .agent/tmp with the drafts and partial results of running agents; "
        "the step deletes nothing any more, and tests/test_no_cleanup_step_drops_work.py pins that"
    ),
    "test_rung3_renames_and_restores_baseline": (
        "the quarantine folder was named after whole seconds only, so a second quarantine in the "
        "same second replaced the files of the first; the name now ends in a unique part"
    ),
    "test_rung2_ref_failure": (
        "renamed, because the step no longer deletes temporary files before it writes the sidecar"
    ),
}


def test_rung2_commits_dirt_to_a_verified_ref_and_survives_restart(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path)
    git = _FakePlumbing()
    fs = _FakeQuarantineFs()

    result = preserve_via_temp_index(
        tmp_path, git=git, fs=fs, ledger=ledger, state_dir=tmp_path / ".agent"
    )

    assert result.outcome == "succeeded"
    assert result.preserved_ref == "refs/ralph-backup/fake"
    assert result.preserved_sidecar is None
    assert "commit_dirt" in git.calls
    assert "ref_is_readable:refs/ralph-backup/fake" in git.calls
    assert _evidence(tmp_path)["rung:preserve_via_temp_index"] == (
        "succeeded:ref=refs/ralph-backup/fake"
    )
    assert _evidence(tmp_path)["preserved:alternate_preservation"] == "refs/ralph-backup/fake"


def test_rung2_ref_failure_writes_verified_sidecar(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    git = _FakePlumbing(commit_ref=None, readable_refs=frozenset())
    fs = _FakeQuarantineFs(existing=git.written)
    result = preserve_via_temp_index(
        tmp_path,
        git=git,
        fs=fs,
        ledger=ledger,
        state_dir=tmp_path / ".agent",
        is_landed=lambda _ref: True,
    )

    assert result.outcome == "succeeded"
    assert result.preserved_sidecar is not None
    assert result.preserved_ref is None
    assert "prune_landed_backup_refs" in git.calls
    assert _evidence(tmp_path)["rung:preserve_via_temp_index"].startswith("succeeded:sidecar=")


def test_rung2_no_verified_copy_fails_without_discarding(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    git = _FakePlumbing(commit_ref=None, readable_refs=frozenset(), fail_patch=True)
    fs = _FakeQuarantineFs()

    result = preserve_via_temp_index(
        tmp_path, git=git, fs=fs, ledger=ledger, state_dir=tmp_path / ".agent"
    )

    assert result.outcome == "failed"
    assert _evidence(tmp_path)["rung:preserve_via_temp_index"] == "failed:no-durable-copy"


def test_rung2_with_no_dirt_succeeds_immediately(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    git = _FakePlumbing(changed=())

    result = preserve_via_temp_index(
        tmp_path, git=git, fs=_FakeQuarantineFs(), ledger=ledger, state_dir=tmp_path
    )

    assert result.outcome == "succeeded"
    assert "commit_dirt" not in git.calls


def test_rung2_unreadable_probe_fails_closed_never_nothing_to_preserve(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    git = _FakePlumbing(changed_unreadable=True)

    result = preserve_via_temp_index(
        tmp_path, git=git, fs=_FakeQuarantineFs(), ledger=ledger, state_dir=tmp_path / ".agent"
    )

    assert result.outcome == "failed"
    assert result.reason == "failed:changed-paths-unreadable"
    assert "commit_dirt" not in git.calls
    assert not any(call.startswith("write_patch") for call in git.calls)
    assert _evidence(tmp_path)["rung:preserve_via_temp_index"] == "failed:changed-paths-unreadable"


def test_rung3_renames_and_restores_baseline(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    git = _FakePlumbing()
    fs = _FakeQuarantineFs()

    result = quarantine_and_restore(
        tmp_path,
        paths=("src/locked.py", "dir-for-file"),
        git=git,
        fs=fs,
        ledger=ledger,
        state_dir=tmp_path / ".agent",
        clock=FakeClock(),
    )

    assert result.outcome == "succeeded"
    locked, folder_for_file = map(Path, result.quarantined_paths)
    assert folder_for_file.name == "dir-for-file"
    assert folder_for_file.parent.parent == tmp_path / ".agent" / "quarantine"
    assert folder_for_file.parent.name.startswith("tick-1000-")
    assert locked == folder_for_file.parent / "src" / "locked.py"
    assert "restore_tree_to_head" in git.calls
    assert _evidence(tmp_path)["rung:quarantine_and_restore"].startswith("succeeded:")


def test_rung3_impossible_rename_skips_to_rung4_not_repeated(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    git = _FakePlumbing()
    fs = _FakeQuarantineFs(rename_fails=frozenset({"dir-for-file"}))

    result = quarantine_and_restore(
        tmp_path,
        paths=("src/locked.py", "dir-for-file"),
        git=git,
        fs=fs,
        ledger=ledger,
        state_dir=tmp_path / ".agent",
        clock=FakeClock(),
    )

    assert result.outcome == "impossible"
    assert result.next_rung is CleanupLadderRung.FRESH_WORKTREE
    assert "restore_tree_to_head" not in git.calls
    assert _evidence(tmp_path)["rung:quarantine_and_restore"].startswith("impossible:")


def test_rung3_restore_failure_is_a_typed_failure(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    git = _FakePlumbing(fail_restore=True)

    result = quarantine_and_restore(
        tmp_path,
        paths=("src/locked.py",),
        git=git,
        fs=_FakeQuarantineFs(),
        ledger=ledger,
        state_dir=tmp_path / ".agent",
        clock=FakeClock(),
    )

    assert result.outcome == "failed"
    assert _evidence(tmp_path)["rung:quarantine_and_restore"] == "failed:restore-tree-to-head"


def test_rung4_records_that_the_folder_was_moved(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    git = _FakePlumbing()

    result = follow_the_target(tmp_path, target="main", git=git, ledger=ledger)

    assert result.outcome == "succeeded"
    assert git.calls == ["follow_target:main"]
    assert _evidence(tmp_path)["salvage:fresh_worktree_rebuild"] == "succeeded"


@pytest.mark.parametrize(
    "reason",
    [
        "already-on-the-target",
        "own-commits-not-in-the-target",
        "uncommitted-changes",
        "operation-in-progress",
        "git-refused",
        "git-gave-no-answer",
    ],
)
def test_rung4_that_moves_nothing_is_a_typed_failure(tmp_path: Path, reason: FollowResult) -> None:
    ledger = _ledger(tmp_path)

    result = follow_the_target(
        tmp_path, target="main", git=_FakePlumbing(follow_result=reason), ledger=ledger
    )

    assert result.outcome == "failed"
    assert result.reason == f"failed:not-moved:{reason}"
    assert _evidence(tmp_path)["rung:rebuild_in_fresh_worktree"] == result.reason
    assert "salvage:fresh_worktree_rebuild" not in _evidence(tmp_path)


def test_rung5_adapts_backs_off_on_the_fake_clock_and_reobserves(tmp_path: Path) -> None:
    clock = FakeClock(initial_time=500.0)
    ledger = _ledger(tmp_path)
    git = _FakePlumbing()
    fs = _FakeQuarantineFs(alternative=tmp_path / "alt-state")
    observed: list[str] = []
    reminders: list[str] = []

    first = adapt_environment_and_retry(
        tmp_path,
        git=git,
        fs=fs,
        env=_FakeEnvProbe("read_only_fs"),
        ledger=ledger,
        clock=clock,
        state_dir=tmp_path / ".agent",
        observe=lambda: _observe_into(observed, "fresh-sig"),
        remind=reminders.append,
    )
    second = adapt_environment_and_retry(
        tmp_path,
        git=git,
        fs=fs,
        env=_FakeEnvProbe("read_only_fs"),
        ledger=ledger,
        clock=clock,
        state_dir=tmp_path / ".agent",
        observe=lambda: "fresh-sig",
        remind=reminders.append,
    )

    assert first.outcome == "waiting"
    assert second.outcome == "waiting"
    assert clock.now() == 503.0
    assert observed == ["fresh-sig"]
    assert "n=1:" in first.reason and "n=2:" in second.reason
    assert "alternative_state_dir" in fs.calls
    assert len(reminders) == 1


def test_rung5_safe_directory_sets_config_for_the_owned_path(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    git = _FakePlumbing()

    result = adapt_environment_and_retry(
        tmp_path,
        git=git,
        fs=_FakeQuarantineFs(),
        env=_FakeEnvProbe("safe_directory"),
        ledger=ledger,
        clock=FakeClock(),
        state_dir=tmp_path / ".agent",
    )

    assert result.outcome == "waiting"
    assert "set_safe_directory" in git.calls
    assert "failure=safe_directory" in result.reason


def test_rung5_healthy_environment_still_reobserves_without_adapting(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    git = _FakePlumbing()
    fs = _FakeQuarantineFs()

    result = adapt_environment_and_retry(
        tmp_path,
        git=git,
        fs=fs,
        env=_FakeEnvProbe(None),
        ledger=ledger,
        clock=FakeClock(),
        state_dir=tmp_path / ".agent",
    )

    assert result.outcome == "waiting"
    assert "set_safe_directory" not in git.calls
    assert "alternative_state_dir" not in fs.calls


def test_restart_resumes_at_the_recorded_rung_without_repeating(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    _record(ledger, "rung:save_and_restore", "succeeded:ref=refs/ralph-backup/one")
    _record(ledger, "rung:preserve_via_temp_index", "intent")
    _record(ledger, "preserved:alternate_preservation", "refs/ralph-backup/one")

    state = _ledger(tmp_path).read()
    assert resume_rung(state) is CleanupLadderRung.ALTERNATE_PRESERVATION
    assert state.ladder_evidence["preserved:alternate_preservation"] == ("refs/ralph-backup/one")

    _record(ledger, "rung:preserve_via_temp_index", "succeeded:ref=refs/ralph-backup/two")
    _record(ledger, "rung:quarantine_and_restore", "impossible:rename-failed:x")
    _record(ledger, "rung:rebuild_in_fresh_worktree", "failed:land")
    _record(ledger, "rung:adapt_environment_and_retry", "waiting:n=1:failure=none:delay=1.0")
    assert resume_rung(_ledger(tmp_path).read()) is CleanupLadderRung.LAST_RESORT
    _record(ledger, "rung:adapt_environment_and_retry", "intent")
    assert resume_rung(_ledger(tmp_path).read()) is CleanupLadderRung.ENVIRONMENT_DEGRADE
    _record(ledger, "rung:adapt_environment_and_retry", "failed:still-broken")
    assert resume_rung(_ledger(tmp_path).read()) is CleanupLadderRung.LAST_RESORT
    _record(ledger, "rung:last_resort_recovery", "succeeded:reset-hard-to=main")
    assert resume_rung(_ledger(tmp_path).read()) is None


def test_resume_rung_starts_at_the_bottom_on_a_fresh_ledger(tmp_path: Path) -> None:
    assert resume_rung(_ledger(tmp_path).read()) is CleanupLadderRung.NORMAL_CLEANUP
    assert set(CLEANUP_LADDER_ORDER) == set(CleanupLadderRung)


def test_ladder_budget_counts_only_cleanup_ladder_charges(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    ledger.charge("sig", NextAction.SAVE_AND_RESTORE.value, is_unknown=False)
    ledger.charge("sig", NextAction.LAND.value, is_unknown=False)
    ledger.charge("sig", NextAction.PRESERVE_VIA_TEMP_INDEX.value, is_unknown=False)
    assert ladder_charge_count(ledger.read()) == 2


def test_record_salvage_attempt_rejects_unknown_kinds(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unknown salvage kind"):
        record_salvage_attempt(_ledger(tmp_path), "diagnostic", "failed:x")


def test_run_ladder_rung_dispatches_quarantine_to_the_executor(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    git = _FakePlumbing()
    result = run_ladder_rung(
        CleanupLadderRung.QUARANTINE,
        root=tmp_path,
        ledger=ledger,
        git=git,
        fs=_FakeQuarantineFs(),
        clock=FakeClock(),
        state_dir=tmp_path / ".agent",
        paths=("src/locked.py",),
        verify_post_condition=lambda _condition: True,
    )
    assert result.rung is CleanupLadderRung.QUARANTINE
    assert result.outcome == "succeeded"
    assert "restore_tree_to_head" in git.calls


def test_run_ladder_rung_normal_cleanup_owns_residue_cleanup(tmp_path: Path) -> None:
    result = run_ladder_rung(
        CleanupLadderRung.NORMAL_CLEANUP,
        root=tmp_path,
        ledger=_ledger(tmp_path),
        git=_FakePlumbing(),
        fs=_FakeQuarantineFs(),
        clock=FakeClock(),
        state_dir=tmp_path / ".agent",
    )
    assert result.outcome == "failed"
    assert result.reason == "failed:baseline-unreadable"


def test_owner_projection_routes_every_ladder_action_to_its_rung() -> None:
    expected = {
        NextAction.SAVE_AND_RESTORE: CleanupLadderRung.NORMAL_CLEANUP,
        NextAction.PRESERVE_VIA_TEMP_INDEX: CleanupLadderRung.ALTERNATE_PRESERVATION,
        NextAction.QUARANTINE_AND_RESTORE: CleanupLadderRung.QUARANTINE,
        NextAction.REBUILD_IN_FRESH_WORKTREE: CleanupLadderRung.FRESH_WORKTREE,
        NextAction.ADAPT_ENVIRONMENT_AND_RETRY: CleanupLadderRung.ENVIRONMENT_DEGRADE,
        NextAction.LAST_RESORT_RECOVERY: CleanupLadderRung.LAST_RESORT,
    }
    for action, rung in expected.items():
        assert ladder_rung_for_action(action) is rung
    non_ladder = set(NextAction) - set(expected)
    assert non_ladder
    for action in non_ladder:
        assert ladder_rung_for_action(action) is None


def test_owner_verdict_carries_the_rung_field_and_defaults_to_none(tmp_path: Path) -> None:
    from ralph.pipeline.integration_observation import (
        HeadState,
        InProgressOwnership,
        IntegrationRecordState,
        Observation,
        TargetVsFeature,
        TargetVsRemote,
        WorktreeState,
    )

    observation = Observation(
        target_vs_feature=TargetVsFeature.EQUAL,
        target_vs_remote=TargetVsRemote.EQUAL,
        worktree=WorktreeState.CLEAN,
        head=HeadState.ATTACHED,
        in_progress_kind=InProgressKind.NONE,
        in_progress_ownership=InProgressOwnership.OWNED,
        record=IntegrationRecordState.NONE,
        agent_active=False,
    )
    verdict = IntegrationOwnerDecision(
        action=project_integration_action(NextAction.LAND),
        reason="clean",
        observation=observation,
        attempts=_ledger(tmp_path).read(),
        escalation_charged=True,
    )
    assert verdict.ladder_rung is None
    routed = IntegrationOwnerDecision(
        action=verdict.action,
        reason=verdict.reason,
        observation=observation,
        attempts=verdict.attempts,
        escalation_charged=True,
        ladder_rung=CleanupLadderRung.QUARANTINE,
    )
    assert routed.ladder_rung is CleanupLadderRung.QUARANTINE


def test_ladder_step_result_defaults() -> None:
    result = LadderStepResult(CleanupLadderRung.QUARANTINE, "failed", "failed:restore-tree-to-head")
    assert result.preserved_ref is None
    assert result.preserved_sidecar is None
    assert result.quarantined_paths == ()
    assert result.next_rung is None
    assert result.evidence == {}


def test_seams_are_runtime_checkable_protocols() -> None:
    assert isinstance(_FakePlumbing(), GitPlumbing)
    assert isinstance(_FakeQuarantineFs(), FileQuarantine)
    assert isinstance(_FakeEnvProbe("disk_full"), EnvironmentProbe)
    assert isinstance(FakeClock(), Clock)
