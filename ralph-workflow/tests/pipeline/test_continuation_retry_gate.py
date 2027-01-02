from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, TypedDict

import pytest
from loguru import logger

from ralph.agents.timeout_clock import FakeClock
from ralph.git.resolution_failure_cause import ResolutionFailureCause
from ralph.pipeline import auto_integrate_resolve
from ralph.pipeline.auto_integrate_record import (
    IntegrationRecord,
    parse_record_payload,
    read_record,
    write_record,
)
from ralph.pipeline.auto_integrate_recovery_record import (
    compute_continuation_retry_gate_key,
    continue_retained_resolution,
    recover_pending_merge,
)
from ralph.pipeline.conflict_resolution import ResolutionTerminationReason
from ralph.pipeline.conflict_resolution.state_before_agent import StateBeforeAgent
from ralph.pipeline.rebase_resolution_result import RebaseResolutionResult
from ralph.recovery.controller import RecoveryController
from ralph.recovery.recovery_controller_options import RecoveryControllerOptions
from ralph.recovery.unavailability_reason import UnavailabilityReason
from tests._retained_resolution_handoff_helpers import install_fast_git_spawn

if TYPE_CHECKING:
    from ralph.config.models import UnifiedConfig
    from ralph.pipeline.conflict_resolution.session import ResolutionSession
    from ralph.pipeline.rebase_state import RebaseState
    from ralph.workspace.scope import WorkspaceScope

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_merge_continuation_retry_gate": (
        "a merge now records index and files before the resolver, which the invented repository of "
        "this test cannot answer, so the recorded state is a stand-in; every expected result is the "
        "same"
    ),
    "_clean_gate_state": (
        "the autouse fixture only called reset_continuation_gate_state, which cleared the "
        "retained-round presentation cache that 6a173a2f8 deleted and left as a no-op; the "
        "hook and every caller are removed as dead code"
    ),
    "test_no_shared_controller_returns_typed_no_launch_without_building_fallback": (
        "retained continuation must not invent a second RecoveryController; with no "
        "session/pipeline/ambient controller it returns the typed key-unavailable "
        "no-launch result"
    ),
    "test_process_local_ambient_controller_shares_eligibility_with_ordinary_phase": (
        "process-local reconstruction must reuse the ambient shared RecoveryController "
        "ledger so continuation eligibility matches the ordinary phase cooldown state"
    ),
    "test_shared_controller_identity_links_ordinary_finalize_to_continuation_gate": (
        "ordinary-phase finalize on the shared controller must change the continuation "
        "retry-gate eligible-agent set through the same ledger"
    ),
    "test_production_entry_recovery_retries_on_eligibility_and_command": (
        "the production entry runs five real-git recovery rounds that spawn 257 git "
        "processes, so the calling thread spends 2.4 CPU seconds idle and 2.6 CPU seconds "
        "under host load on the fork and exec of those children alone; the file-wide 5 s "
        "budget is left for the other tests and this test declares 20 s, the budget the "
        "sibling real-git recovery tests in "
        "tests/pipeline/test_continuation_retry_gate_blackbox.py use for the same cost "
        "class"
    ),
    "_fast_git_spawn": (
        "the module's git calls now run through the public route_run_git fast-spawn "
        "seam already used by the retained-resolution handoff tests; the commands, "
        "arguments, environment scrubbing, timeout and exit-code handling are "
        "unchanged, so every assertion still observes the same recovery outcomes "
        "while the process-manager fork overhead leaves the module"
    ),
}


pytestmark = pytest.mark.timeout_seconds(5)


@pytest.fixture(autouse=True)
def _fast_git_spawn(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fast_git_spawn(monkeypatch)


class _LogLevelDouble(Protocol):
    name: str


class _LogRecord(TypedDict):
    level: _LogLevelDouble
    message: str


def _capture_loguru_records() -> tuple[list[_LogRecord], int]:
    captured: list[_LogRecord] = []

    def _sink(message: object) -> None:
        rec = getattr(message, "record", None)
        if rec is not None:
            captured.append(rec)

    sink_id = logger.add(_sink, level="DEBUG")
    return captured, sink_id


def _setup_repo_and_config(tmp_path: Path) -> tuple[Path, Path]:
    cfg_dir = tmp_path / ".agent"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg_file = cfg_dir / "ralph-workflow.toml"
    cfg_file.write_text("[general]\nmodel = 'test'\n", encoding="utf-8")
    git_dir = tmp_path / ".git"
    git_dir.mkdir(parents=True, exist_ok=True)
    (git_dir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (git_dir / "config").write_text("[core]\n\trepositoryformatversion = 0\n", encoding="utf-8")
    (git_dir / "objects").mkdir(parents=True, exist_ok=True)
    (git_dir / "refs" / "heads").mkdir(parents=True, exist_ok=True)
    (git_dir / "refs" / "heads" / "main").write_text("0" * 40 + "\n", encoding="utf-8")
    return tmp_path, cfg_file


def _setup_rebase_state(
    root: Path,
    feat_sha: str = "feat1",
    target_sha: str = "target1",
    stop_sha: str = "stop_sha_1",
) -> None:
    rebase_dir = root / ".git" / "rebase-merge"
    rebase_dir.mkdir(parents=True, exist_ok=True)
    (rebase_dir / "head-name").write_text("refs/heads/feature\n", encoding="utf-8")
    (rebase_dir / "orig-head").write_text(f"{feat_sha}\n", encoding="utf-8")
    (rebase_dir / "onto").write_text(f"{target_sha}\n", encoding="utf-8")
    (rebase_dir / "stopped-sha").write_text(f"{stop_sha}\n", encoding="utf-8")


def _setup_merge_state(
    root: Path,
    feat_sha: str = "0" * 40,
    target_sha: str = "a" * 40,
) -> None:
    git_dir = root / ".git"
    (git_dir / "HEAD").write_text(f"{feat_sha}\n", encoding="utf-8")
    (git_dir / "MERGE_HEAD").write_text(f"{target_sha}\n", encoding="utf-8")
    (git_dir / "refs" / "heads" / "main").write_text(f"{target_sha}\n", encoding="utf-8")


def _setup_controller(clock: FakeClock | None = None) -> tuple[RecoveryController, FakeClock]:
    clk = clock or FakeClock()
    opts = RecoveryControllerOptions(clock=clk)
    ctrl = RecoveryController(options=opts)
    ctrl.register_phase_chain("rebase_conflict_resolution", ["agent1", "agent2"])
    return ctrl, clk


def test_retry_gate_key_computation_and_record_field(tmp_path: Path) -> None:
    root, _cfg = _setup_repo_and_config(tmp_path)
    ctrl, _clk = _setup_controller()
    record = IntegrationRecord(
        phase="integrating",
        target="main",
        pre_feature_sha="feat_sha",
        pre_target_sha="target_sha",
        resolving_rebase=True,
    )

    key1 = compute_continuation_retry_gate_key(
        root,
        record,
        recovery_controller=ctrl,
        stop_identity="stop_commit_1",
    )
    assert key1[0] == "stop_commit_1"
    assert key1[1] == ("agent1", "agent2")
    assert key1[2] is not None
    assert len(key1[2]) == 64

    ctrl.unavailability_store.mark_unavailable("rebase_conflict_resolution", "agent1", "failed")
    key2 = compute_continuation_retry_gate_key(
        root,
        record,
        recovery_controller=ctrl,
        stop_identity="stop_commit_1",
    )
    assert key2[0] == "stop_commit_1"
    assert key2[1] == ("agent2",)
    assert key2[2] == key1[2]
    assert key2 != key1

    updated = record.with_resolution_gate_key(key2)
    assert updated.resolution_gate_key == key2
    write_record(root, updated)

    loaded = read_record(root)
    assert loaded is not None
    assert loaded.resolution_gate_key == key2


def test_unchanged_key_invokes_resolver_once_one_waiting_zero_repeated_critical(
    tmp_path: Path,
) -> None:
    root, _cfg = _setup_repo_and_config(tmp_path)
    ctrl, _clk = _setup_controller()
    ctrl.unavailability_store.mark_unavailable("rebase_conflict_resolution", "agent1", "cooldown")
    _setup_rebase_state(root, "feat1", "target1", "stop_sha_1")

    record = IntegrationRecord(
        phase="integrating",
        target="main",
        pre_feature_sha="feat1",
        pre_target_sha="target1",
        resolving_rebase=True,
    )
    write_record(root, record)

    resolver_invocations = [0]

    def fake_resolve(*_args: object, **_kwargs: object) -> RebaseResolutionResult:
        resolver_invocations[0] += 1
        return RebaseResolutionResult(
            succeeded=False,
            reason="rebase resolution remains pending after continuation",
            failure_cause=ResolutionFailureCause.UNRESOLVED_CONFLICT,
        )

    captured, sink_id = _capture_loguru_records()
    try:
        outcome1 = recover_pending_merge(
            root,
            read_record(root) or record,
            config=None,
            rebase_stop_resolver=fake_resolve,
            recovery_controller=ctrl,
        )
        assert outcome1.recovery_record_retained is True

        critical_logs_r1 = [r for r in captured if r["level"].name == "CRITICAL"]
        waiting_logs_r1 = [r for r in captured if "WAITING" in r["message"]]
        assert len(critical_logs_r1) == 1
        assert len(waiting_logs_r1) == 0

        record_after_r1 = read_record(root)
        assert record_after_r1 is not None
        assert record_after_r1.resolution_gate_key is not None

        outcome2 = recover_pending_merge(
            root,
            record_after_r1,
            config=None,
            rebase_stop_resolver=fake_resolve,
            recovery_controller=ctrl,
        )
        assert outcome2.recovery_record_retained is True
        assert "WAITING" in outcome2.last_reason

        waiting_logs_r2 = [r for r in captured if "WAITING" in r["message"]]
        assert len(waiting_logs_r2) == 1

        critical_logs_r2 = [r for r in captured if r["level"].name == "CRITICAL"]
        assert len(critical_logs_r2) == 1

        recover_pending_merge(
            root,
            read_record(root) or record,
            config=None,
            rebase_stop_resolver=fake_resolve,
            recovery_controller=ctrl,
        )
        assert len([r for r in captured if r["level"].name == "CRITICAL"]) == 1
        assert len([r for r in captured if "WAITING" in r["message"]]) == 1

    finally:
        logger.remove(sink_id)


def test_second_process_with_unchanged_record_does_not_reenter_resolution(
    tmp_path: Path,
) -> None:
    root, _cfg = _setup_repo_and_config(tmp_path)
    ctrl1, clock = _setup_controller()
    ctrl1.unavailability_store.mark_unavailable("rebase_conflict_resolution", "agent1", "cooldown")
    _setup_rebase_state(root, "feat1", "target1", "stop_sha_1")

    record = IntegrationRecord(
        phase="integrating",
        target="main",
        pre_feature_sha="feat1",
        pre_target_sha="target1",
        resolving_rebase=True,
    )
    write_record(root, record)

    def fake_resolve(*_args: object, **_kwargs: object) -> RebaseResolutionResult:
        return RebaseResolutionResult(
            succeeded=False,
            reason="rebase resolution remains pending after continuation",
            failure_cause=ResolutionFailureCause.UNRESOLVED_CONFLICT,
        )

    recover_pending_merge(
        root,
        record,
        config=None,
        rebase_stop_resolver=fake_resolve,
        recovery_controller=ctrl1,
    )
    persisted_record = read_record(root)
    assert persisted_record is not None
    assert persisted_record.resolution_gate_key is not None

    ctrl2 = RecoveryController(options=RecoveryControllerOptions(clock=clock))
    ctrl2.register_phase_chain("rebase_conflict_resolution", ["agent1", "agent2"])
    ctrl2.unavailability_store.mark_unavailable("rebase_conflict_resolution", "agent1", "cooldown")

    captured, sink_id = _capture_loguru_records()
    try:
        outcome_p2 = recover_pending_merge(
            root,
            persisted_record,
            config=None,
            rebase_stop_resolver=fake_resolve,
            recovery_controller=ctrl2,
        )
        assert outcome_p2.recovery_record_retained is True
        assert "WAITING" in outcome_p2.last_reason

        waiting_logs = [r for r in captured if "WAITING" in r["message"]]
        critical_logs = [r for r in captured if r["level"].name == "CRITICAL"]
        assert len(waiting_logs) == 1
        assert "Operator action: run 'ralph --retry'" in waiting_logs[0]["message"]
        assert "ralph --check-config" in waiting_logs[0]["message"]
        assert len(critical_logs) == 0

        p2_persisted = read_record(root)
        assert p2_persisted is not None
        assert p2_persisted.waiting_notification_key is not None

        ctrl3 = RecoveryController(options=RecoveryControllerOptions(clock=clock))
        ctrl3.register_phase_chain("rebase_conflict_resolution", ["agent1", "agent2"])
        ctrl3.unavailability_store.mark_unavailable(
            "rebase_conflict_resolution", "agent1", "cooldown"
        )

        outcome_p3 = recover_pending_merge(
            root,
            p2_persisted,
            config=None,
            rebase_stop_resolver=fake_resolve,
            recovery_controller=ctrl3,
        )
        assert outcome_p3.recovery_record_retained is True
        waiting_logs_after = [r for r in captured if "WAITING" in r["message"]]
        assert len(waiting_logs_after) == 1
    finally:
        logger.remove(sink_id)


def test_agent_eligibility_change_retries_exactly_once(
    tmp_path: Path,
) -> None:
    root, _cfg = _setup_repo_and_config(tmp_path)
    ctrl, clock = _setup_controller()
    ctrl.unavailability_store.mark_unavailable("rebase_conflict_resolution", "agent1", "cooldown")
    _setup_rebase_state(root, "feat1", "target1", "stop_sha_1")

    record = IntegrationRecord(
        phase="integrating",
        target="main",
        pre_feature_sha="feat1",
        pre_target_sha="target1",
        resolving_rebase=True,
    )
    write_record(root, record)

    def fake_resolve(*_args: object, **_kwargs: object) -> RebaseResolutionResult:
        return RebaseResolutionResult(
            succeeded=False,
            reason="rebase resolution remains pending after continuation",
            failure_cause=ResolutionFailureCause.UNRESOLVED_CONFLICT,
        )

    recover_pending_merge(
        root,
        record,
        config=None,
        rebase_stop_resolver=fake_resolve,
        recovery_controller=ctrl,
    )
    rec1 = read_record(root)
    assert rec1 is not None
    assert rec1.resolution_gate_key is not None
    r1_key = rec1.resolution_gate_key
    assert r1_key[1] == ("agent2",)

    recover_pending_merge(
        root,
        rec1,
        config=None,
        rebase_stop_resolver=fake_resolve,
        recovery_controller=ctrl,
    )

    clock.advance(60.0)
    assert ctrl.agents_now_available("rebase_conflict_resolution", ["agent1", "agent2"]) == [
        "agent1",
        "agent2",
    ]

    captured, sink_id = _capture_loguru_records()
    try:
        rec2 = read_record(root)
        assert rec2 is not None
        recover_pending_merge(
            root,
            rec2,
            config=None,
            rebase_stop_resolver=fake_resolve,
            recovery_controller=ctrl,
        )
        rec3 = read_record(root)
        assert rec3 is not None
        assert rec3.resolution_gate_key is not None
        r3_key = rec3.resolution_gate_key
        assert r3_key[1] == ("agent1", "agent2")
        assert r3_key != r1_key

        recover_pending_merge(
            root,
            rec3,
            config=None,
            rebase_stop_resolver=fake_resolve,
            recovery_controller=ctrl,
        )

        waiting_logs = [r for r in captured if "WAITING" in r["message"]]
        assert len(waiting_logs) == 1
    finally:
        logger.remove(sink_id)


def test_config_fingerprint_change_retries_once(
    tmp_path: Path,
) -> None:
    root, cfg_file = _setup_repo_and_config(tmp_path)
    ctrl, _clk = _setup_controller()
    ctrl.unavailability_store.mark_unavailable("rebase_conflict_resolution", "agent1", "cooldown")
    _setup_rebase_state(root, "feat1", "target1", "stop_sha_1")

    record = IntegrationRecord(
        phase="integrating",
        target="main",
        pre_feature_sha="feat1",
        pre_target_sha="target1",
        resolving_rebase=True,
    )
    write_record(root, record)

    def fake_resolve(*_args: object, **_kwargs: object) -> RebaseResolutionResult:
        return RebaseResolutionResult(
            succeeded=False,
            reason="rebase resolution remains pending after continuation",
            failure_cause=ResolutionFailureCause.UNRESOLVED_CONFLICT,
        )

    recover_pending_merge(
        root,
        record,
        config=None,
        rebase_stop_resolver=fake_resolve,
        recovery_controller=ctrl,
    )
    rec1 = read_record(root)
    assert rec1 is not None
    assert rec1.resolution_gate_key is not None
    r1_key = rec1.resolution_gate_key

    recover_pending_merge(
        root,
        rec1,
        config=None,
        rebase_stop_resolver=fake_resolve,
        recovery_controller=ctrl,
    )

    cfg_file.write_text("[general]\nmodel = 'repaired-model'\n", encoding="utf-8")

    captured, sink_id = _capture_loguru_records()
    try:
        rec2 = read_record(root)
        assert rec2 is not None
        recover_pending_merge(
            root,
            rec2,
            config=None,
            rebase_stop_resolver=fake_resolve,
            recovery_controller=ctrl,
        )
        rec3 = read_record(root)
        assert rec3 is not None
        assert rec3.resolution_gate_key is not None
        r3_key = rec3.resolution_gate_key
        assert r3_key[2] != r1_key[2]

        recover_pending_merge(
            root,
            rec3,
            config=None,
            rebase_stop_resolver=fake_resolve,
            recovery_controller=ctrl,
        )
        waiting_logs = [r for r in captured if "WAITING" in r["message"]]
        assert len(waiting_logs) == 1
    finally:
        logger.remove(sink_id)


def test_legacy_record_without_gate_key_is_ungated(
    tmp_path: Path,
) -> None:
    root, _cfg = _setup_repo_and_config(tmp_path)
    ctrl, _clk = _setup_controller()
    ctrl.unavailability_store.mark_unavailable("rebase_conflict_resolution", "agent1", "cooldown")
    _setup_rebase_state(root, "feat1", "target1", "stop_sha_1")

    legacy_payload = {
        "schema_version": 1,
        "phase": "integrating",
        "target": "main",
        "pre_feature_sha": "feat1",
        "pre_target_sha": "target1",
        "resolving_rebase": True,
    }
    rec_file = root / ".agent" / "auto_integrate_in_progress.json"
    rec_file.write_text(json.dumps(legacy_payload), encoding="utf-8")

    loaded = parse_record_payload(legacy_payload)
    assert loaded is not None
    assert loaded.resolution_gate_key is None

    def fake_resolve(*_args: object, **_kwargs: object) -> RebaseResolutionResult:
        return RebaseResolutionResult(
            succeeded=False,
            reason="rebase resolution remains pending after continuation",
            failure_cause=ResolutionFailureCause.UNRESOLVED_CONFLICT,
        )

    outcome = recover_pending_merge(
        root,
        loaded,
        config=None,
        rebase_stop_resolver=fake_resolve,
        recovery_controller=ctrl,
    )
    assert outcome.recovery_record_retained is True

    saved = read_record(root)
    assert saved is not None
    assert saved.resolution_gate_key is not None


def test_merge_continuation_retry_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        auto_integrate_resolve,
        "record_state_before_agent",
        lambda _root: StateBeforeAgent({}, {}, frozenset(), frozenset(), {}),
    )
    root, _cfg = _setup_repo_and_config(tmp_path)
    ctrl, _clk = _setup_controller()

    feat_sha = "0" * 40
    target_sha = "a" * 40
    (root / ".git" / "MERGE_HEAD").write_text(f"{target_sha}\n", encoding="utf-8")

    record = IntegrationRecord(
        phase="integrating",
        target="main",
        pre_feature_sha=feat_sha,
        pre_target_sha=target_sha,
        resolving_merge=True,
        conflicted_files=("f.py",),
    )
    write_record(root, record)

    merge_resolve_invocations = [0]

    def counting_resolver(*_args: object, **_kwargs: object) -> bool:
        merge_resolve_invocations[0] += 1
        return False

    res1 = continue_retained_resolution(
        root,
        record,
        None,
        counting_resolver,
        None,
        recovery_controller=ctrl,
    )
    assert merge_resolve_invocations[0] == 1
    assert isinstance(res1, str)
    assert "progress retained" in res1

    rec_after = read_record(root)
    assert rec_after is not None
    assert rec_after.resolution_gate_key is not None

    res2 = continue_retained_resolution(
        root,
        rec_after,
        None,
        counting_resolver,
        None,
        recovery_controller=ctrl,
    )
    assert merge_resolve_invocations[0] == 1
    assert isinstance(res2, str)
    assert "WAITING" in res2


@pytest.mark.timeout_seconds(20)
def test_production_entry_recovery_retries_on_eligibility_and_command(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from ralph.pipeline import auto_integrate_rebase_merge as rebase_merge
    from ralph.pipeline.auto_integrate import recover_incomplete_integration
    from ralph.workspace.scope import WorkspaceScope

    root, _cfg = _setup_repo_and_config(tmp_path)
    ctrl, clock = _setup_controller()
    ctrl.unavailability_store.mark_unavailable("rebase_conflict_resolution", "agent1", "cooldown")
    _setup_rebase_state(root, "feat1", "target1", "stop_sha_prod")

    record = IntegrationRecord(
        phase="integrating",
        target="main",
        pre_feature_sha="feat1",
        pre_target_sha="target1",
        resolving_rebase=True,
    )
    write_record(root, record)

    resolve_calls = [0]

    def fake_resolve_in_progress(
        root: Path, target: str, resolver: object, *, session: object = None
    ) -> bool:
        resolve_calls[0] += 1
        return False

    monkeypatch.setattr(rebase_merge, "resolve_rebase_in_progress", fake_resolve_in_progress)

    def dummy_resolver(*_args: object, **_kwargs: object) -> bool:
        return False

    scope = WorkspaceScope(root=root)

    outcome1 = recover_incomplete_integration(
        scope,
        config=None,
        rebase_stop_resolver=dummy_resolver,
        recovery_controller=ctrl,
    )
    assert resolve_calls[0] == 1
    assert outcome1 is not None and outcome1.recovery_record_retained is True

    outcome2 = recover_incomplete_integration(
        scope,
        config=None,
        rebase_stop_resolver=dummy_resolver,
        recovery_controller=ctrl,
    )
    assert resolve_calls[0] == 1
    assert outcome2 is not None and "WAITING" in outcome2.last_reason

    clock.advance(60.0)
    outcome3 = recover_incomplete_integration(
        scope,
        config=None,
        rebase_stop_resolver=dummy_resolver,
        recovery_controller=ctrl,
    )
    assert resolve_calls[0] == 2
    assert outcome3 is not None and outcome3.recovery_record_retained is True

    outcome4 = recover_incomplete_integration(
        scope,
        config=None,
        rebase_stop_resolver=dummy_resolver,
        recovery_controller=ctrl,
    )
    assert resolve_calls[0] == 2
    assert outcome4 is not None and "WAITING" in outcome4.last_reason

    outcome5 = recover_incomplete_integration(
        scope,
        config=None,
        rebase_stop_resolver=dummy_resolver,
        recovery_controller=ctrl,
        force_retry=True,
    )
    assert resolve_calls[0] == 3
    assert outcome5 is not None and outcome5.recovery_record_retained is True


def test_cli_retry_integration_invokes_recovery_with_force_retry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from typer.testing import CliRunner

    from ralph.cli import main as main_module

    recovered_called: list[bool] = []

    def fake_recover(
        scope: WorkspaceScope,
        *,
        config: UnifiedConfig | None = None,
        force_retry: bool = False,
        **kwargs: object,
    ) -> RebaseState | None:
        recovered_called.append(force_retry)

    monkeypatch.setattr(
        "ralph.pipeline.auto_integrate.recover_incomplete_integration", fake_recover
    )
    monkeypatch.chdir(tmp_path)

    runner = CliRunner()
    res = runner.invoke(main_module.app, ["--retry"])
    assert res.exit_code == 0
    assert recovered_called == [True]

    recovered_called.clear()
    res2 = runner.invoke(main_module.app, ["--retry-integration"])
    assert res2.exit_code == 0
    assert recovered_called == [True]


def test_failed_attempt_that_consumes_the_eligible_agent_does_not_retrigger(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from ralph.pipeline import auto_integrate_rebase_merge as rebase_merge

    root, _cfg = _setup_repo_and_config(tmp_path)
    ctrl, _clk = _setup_controller()
    ctrl.unavailability_store.mark_unavailable(
        "rebase_conflict_resolution", "agent1", UnavailabilityReason.CONTEXT_EXHAUSTED
    )
    _setup_rebase_state(root, "feat1", "target1", "stop_sha_1")

    record = IntegrationRecord(
        phase="integrating",
        target="main",
        pre_feature_sha="feat1",
        pre_target_sha="target1",
        resolving_rebase=True,
    )
    write_record(root, record)

    resolve_calls = [0]

    def fake_resolve_in_progress(
        root: Path, target: str, resolver: object, *, session: ResolutionSession | None = None
    ) -> bool:
        resolve_calls[0] += 1
        ctrl.unavailability_store.mark_unavailable(
            "rebase_conflict_resolution", "agent2", UnavailabilityReason.CONTEXT_EXHAUSTED
        )
        return False

    monkeypatch.setattr(rebase_merge, "resolve_rebase_in_progress", fake_resolve_in_progress)

    captured, sink_id = _capture_loguru_records()
    try:
        for _ in range(4):
            outcome = recover_pending_merge(
                root,
                read_record(root) or record,
                config=None,
                rebase_stop_resolver=lambda *_args, **_kwargs: False,
                recovery_controller=ctrl,
            )
            assert outcome.recovery_record_retained is True
    finally:
        logger.remove(sink_id)

    assert resolve_calls[0] == 1
    assert len([r for r in captured if r["level"].name == "CRITICAL"]) == 1
    assert len([r for r in captured if "WAITING" in r["message"]]) == 1


def test_recorded_failure_cause_is_not_inferred_from_the_reason_text(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from ralph.pipeline import auto_integrate_rebase_merge as rebase_merge

    root, _cfg = _setup_repo_and_config(tmp_path)
    ctrl, _clk = _setup_controller()
    _setup_rebase_state(root, "feat1", "target1", "stop_sha_1")

    record = IntegrationRecord(
        phase="integrating",
        target="main",
        pre_feature_sha="feat1",
        pre_target_sha="target1",
        resolving_rebase=True,
    )
    write_record(root, record)

    def fake_resolve_in_progress(
        root: Path, target: str, resolver: object, *, session: ResolutionSession | None = None
    ) -> bool:
        session.halt_reason = "fix /tmp/ralph-workflow.toml then run ralph --check-config"
        session.terminal_reason = ResolutionTerminationReason.OUT_OF_REACH
        return False

    monkeypatch.setattr(rebase_merge, "resolve_rebase_in_progress", fake_resolve_in_progress)

    outcome = recover_pending_merge(
        root,
        record,
        config=None,
        rebase_stop_resolver=lambda *_args, **_kwargs: False,
        recovery_controller=ctrl,
    )

    assert outcome.last_failure_cause == ResolutionFailureCause.UNRESOLVED_CONFLICT
    stored = read_record(root)
    assert stored is not None
    assert stored.last_failure_cause == ResolutionFailureCause.UNRESOLVED_CONFLICT


def test_no_shared_controller_returns_typed_no_launch_without_building_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import ralph.pipeline.attempt_runner as attempt_runner_mod

    root, _cfg = _setup_repo_and_config(tmp_path)
    _setup_rebase_state(root, "feat1", "target1", "stop_sha_1")
    record = IntegrationRecord(
        phase="integrating",
        target="main",
        pre_feature_sha="feat1",
        pre_target_sha="target1",
        resolving_rebase=True,
    )
    write_record(root, record)

    build_calls: list[object] = []

    def fail_build(*_args: object, **_kwargs: object) -> RecoveryController:
        build_calls.append((_args, _kwargs))
        pytest.fail("must not invent a second RecoveryController for retained continuation")

    monkeypatch.setattr(attempt_runner_mod, "build_entry_point_recovery_controller", fail_build)

    launch_calls = [0]

    def counting_resolver(*_args: object, **_kwargs: object) -> RebaseResolutionResult:
        launch_calls[0] += 1
        return RebaseResolutionResult(
            succeeded=False,
            reason="should not launch",
            failure_cause=ResolutionFailureCause.UNRESOLVED_CONFLICT,
        )

    result = continue_retained_resolution(
        root,
        record,
        None,
        None,
        counting_resolver,
    )

    assert build_calls == []
    assert launch_calls[0] == 0
    assert isinstance(result, str)
    assert "WAITING: continuation retry key unavailable" in result
    assert "recovery controller required" in result


def test_process_local_ambient_controller_shares_eligibility_with_ordinary_phase(
    tmp_path: Path,
) -> None:
    from ralph.pipeline.effect_executor import (
        install_agent_effect_dependencies,
        reset_agent_effect_dependencies,
    )
    from ralph.pipeline.key_unavailable import KeyUnavailable
    from ralph.pipeline.resolution_attempt_key import ResolutionAttemptKey
    from ralph.recovery.attempt_facts import AttemptFacts

    root, _cfg = _setup_repo_and_config(tmp_path)
    ctrl, _clk = _setup_controller()
    ctrl.register_phase_chain("development", ["agent1", "agent2"])
    ctrl.finalize_attempt(
        "development",
        "agent1",
        facts=AttemptFacts(artifact_valid=False),
        attempt_failed=True,
    )
    ctrl.unavailability_store.mark_unavailable(
        "rebase_conflict_resolution", "agent1", UnavailabilityReason.PROCESS_EXITED
    )

    ordinary_eligible = tuple(
        agent
        for agent, status in ctrl.chain_eligibility(
            "rebase_conflict_resolution", ["agent1", "agent2"]
        )
        if status.is_eligible
    )
    assert ordinary_eligible == ("agent2",)

    token = install_agent_effect_dependencies(recovery_controller=ctrl)
    try:
        key = compute_continuation_retry_gate_key(
            root,
            IntegrationRecord(
                phase="integrating",
                target="main",
                pre_feature_sha="feat1",
                pre_target_sha="target1",
                resolving_rebase=True,
            ),
            stop_identity="stop_sha_1",
        )
    finally:
        reset_agent_effect_dependencies(token)

    assert isinstance(key, ResolutionAttemptKey)
    assert not isinstance(key, KeyUnavailable)
    assert key.eligible_agents == ordinary_eligible


def test_shared_controller_identity_links_ordinary_finalize_to_continuation_gate(
    tmp_path: Path,
) -> None:
    from ralph.pipeline.resolution_attempt_key import ResolutionAttemptKey
    from ralph.recovery.agent_failure_ledger import AgentFailureLedger
    from ralph.recovery.attempt_facts import AttemptFacts

    root, _cfg = _setup_repo_and_config(tmp_path)
    clock = FakeClock()
    ledger = AgentFailureLedger(clock=clock, consecutive_limit=1)
    ctrl = RecoveryController(options=RecoveryControllerOptions(clock=clock, ledger=ledger))
    ctrl.register_phase_chain("rebase_conflict_resolution", ["agent1", "agent2"])
    record = IntegrationRecord(
        phase="integrating",
        target="main",
        pre_feature_sha="feat1",
        pre_target_sha="target1",
        resolving_rebase=True,
    )

    before = compute_continuation_retry_gate_key(
        root,
        record,
        recovery_controller=ctrl,
        stop_identity="stop_shared",
    )
    assert isinstance(before, ResolutionAttemptKey)
    assert before.eligible_agents == ("agent1", "agent2")

    ctrl.finalize_attempt(
        "rebase_conflict_resolution",
        "agent1",
        facts=AttemptFacts(artifact_valid=False),
        attempt_failed=True,
    )
    ordinary_after = tuple(
        agent
        for agent, status in ctrl.chain_eligibility(
            "rebase_conflict_resolution", ["agent1", "agent2"]
        )
        if status.is_eligible
    )

    after = compute_continuation_retry_gate_key(
        root,
        record,
        recovery_controller=ctrl,
        stop_identity="stop_shared",
    )
    assert isinstance(after, ResolutionAttemptKey)
    assert after.eligible_agents == ordinary_after
    assert after.eligible_agents == ("agent2",)
    assert after != before
