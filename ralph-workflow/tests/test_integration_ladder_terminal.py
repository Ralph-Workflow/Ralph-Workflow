from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest
from loguru import logger

from ralph.config.models import UnifiedConfig
from ralph.pipeline import RebaseOutcomeKind, escalate_record_fact_outcome, run_loop
from ralph.pipeline.auto_integrate_record import IntegrationRecord, write_record
from ralph.pipeline.integration_decision import CleanupLadderRung
from ralph.pipeline.integration_ladder import (
    LAST_RESORT_TERMINAL_NO_SIGNATURE,
    ensure_preserved_copy,
    run_ladder_rung,
)
from ralph.pipeline.integration_owner import RecordFactOutcome
from ralph.pipeline.rebase_state import RebaseState
from ralph.pipeline.retry_diagnostic import RetryDiagnosticHooks, wait_for_integration_retry
from ralph.pipeline.state import PipelineState
from ralph.policy.models import AgentsPolicy, PhaseDefinition, PhaseTransition, PipelinePolicy
from ralph.workspace.scope import WorkspaceScope
from tests._fake_git_clock import FakeClock
from tests._integration_ladder_fakes import (
    _evidence,
    _FakePlumbing,
    _FakeQuarantineFs,
    _ledger,
    _seed_terminal_rungs,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from ralph.pipeline.integration_attempt_ledger import AttemptLedger

pytestmark = pytest.mark.timeout_seconds(30)

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "_DESTRUCTIVE_GIT_CALLS": (
        "recreate_worktree is gone: it has changed nothing since a worktree is no longer deleted "
        "to create it again, and the last resort could not reach it without a .git link"
    ),
    "test_reset_capable_rung_creates_the_preserved_copy_before_the_reset": (
        "the lookup no longer falls back to a copy in the ledger, which could be weeks old, so "
        "the test reads the new copy from the ledger itself; the asserted copy is the same"
    ),
    "test_an_older_copy_in_the_ledger_does_not_replace_a_new_one": (
        "the ledger keeps its entries for good, so a copy from weeks ago stood in for the current "
        "work; the test that pinned skipping the copy now pins that a new one is made"
    ),
    "terminal_complete_in_place": (
        "ladder terminals now emit complete_in_place with a resume point instead of "
        "NeedsOperator; assertions pin the autonomous terminal wording"
    ),
}

_DESTRUCTIVE_GIT_CALLS = (
    "reset_hard",
    "abort_operation",
    "remove_operation_state",
    "restore_tree_to_head",
    "remove_stale_locks",
)


@contextmanager
def _captured_warnings() -> Iterator[list[str]]:
    messages: list[str] = []
    handler_id = logger.add(
        lambda message: messages.append(str(message.record["message"])),
        level="WARNING",
    )
    try:
        yield messages
    finally:
        logger.remove(handler_id)


@contextmanager
def _captured_records() -> Iterator[list[tuple[str, str]]]:
    records: list[tuple[str, str]] = []
    handler_id = logger.add(
        lambda message: records.append(
            (str(message.record["level"].name), str(message.record["message"]))
        ),
        level="INFO",
    )
    try:
        yield records
    finally:
        logger.remove(handler_id)


def _record(**overrides: object) -> IntegrationRecord:
    base: dict[str, object] = {
        "phase": "integrating",
        "target": "main",
        "pre_feature_sha": "a" * 40,
        "pre_target_sha": "b" * 40,
        "integrated_feature_sha": "c" * 40,
        "rebase_continue_head": "f" * 40,
        "rebase_continue_stop": "d" * 40,
        "rebase_continue_tree": "1" * 40,
        "merge_commit_parent": "e" * 40,
    }
    base.update(overrides)
    return IntegrationRecord.model_validate(base)


def _exhausted_ledger(tmp_path: Path) -> AttemptLedger:
    ledger = _ledger(tmp_path)
    _seed_terminal_rungs(ledger)
    return ledger


def test_disabled_rung6_ends_the_ladder_in_a_terminal_outcome(tmp_path: Path) -> None:
    ledger = _exhausted_ledger(tmp_path)
    git = _FakePlumbing(changed=())

    step = escalate_record_fact_outcome(
        tmp_path,
        _record(),
        RecordFactOutcome.DIAGNOSTIC_BUDGET_SPENT,
        reason="diagnostic budget spent",
        ledger=ledger,
        git=git,
        fs=_FakeQuarantineFs(),
        clock=FakeClock(),
        state_dir=tmp_path / ".agent",
    )

    assert step.rung is CleanupLadderRung.LAST_RESORT
    assert step.outcome == "terminal"
    assert step.outcome != "failed"
    assert step.reason == LAST_RESORT_TERMINAL_NO_SIGNATURE
    assert not any(call.startswith(_DESTRUCTIVE_GIT_CALLS) for call in git.calls), git.calls


def test_changed_resolution_key_reopens_the_terminal_attempt(tmp_path: Path) -> None:
    ledger = _exhausted_ledger(tmp_path)
    git = _FakePlumbing(changed=())
    first_key = ("stop-a", ("resolver-a",), "config-a")
    second_key = ("stop-b", ("resolver-a",), "config-a")

    with _captured_records() as captured:
        first = escalate_record_fact_outcome(
            tmp_path,
            _record(resolution_gate_key=first_key),
            RecordFactOutcome.DIAGNOSTIC_BUDGET_SPENT,
            reason="diagnostic budget spent",
            ledger=ledger,
            git=git,
            fs=_FakeQuarantineFs(),
            clock=FakeClock(),
            state_dir=tmp_path / ".agent",
        )
        second = escalate_record_fact_outcome(
            tmp_path,
            _record(resolution_gate_key=second_key),
            RecordFactOutcome.DIAGNOSTIC_BUDGET_SPENT,
            reason="diagnostic budget spent",
            ledger=ledger,
            git=git,
            fs=_FakeQuarantineFs(),
            clock=FakeClock(),
            state_dir=tmp_path / ".agent",
        )

    terminal = [message for _level, message in captured if "complete_in_place" in message]
    assert first.outcome == "terminal"
    assert second.outcome == "terminal"
    assert len(terminal) == 2, captured


def test_terminal_operator_message_names_head_expected_shas_and_resume_command(
    tmp_path: Path,
) -> None:
    ledger = _exhausted_ledger(tmp_path)
    git = _FakePlumbing(changed=())

    with _captured_warnings() as warnings:
        escalate_record_fact_outcome(
            tmp_path,
            _record(),
            RecordFactOutcome.DIAGNOSTIC_BUDGET_SPENT,
            reason="diagnostic budget spent",
            ledger=ledger,
            git=git,
            fs=_FakeQuarantineFs(),
            clock=FakeClock(),
            state_dir=tmp_path / ".agent",
        )

    terminal = [message for message in warnings if "Integration ladder terminal state:" in message]
    assert len(terminal) == 1, warnings
    message = terminal[0]
    assert "observed HEAD abc123" in message
    assert f"integrated_feature_sha={'c' * 40}" in message
    assert f"pre_target_sha={'b' * 40}" in message
    assert f"pre_feature_sha={'a' * 40}" in message
    assert f"rebase_continue_stop={'d' * 40}" in message
    assert f"rebase_continue_head={'f' * 40}" in message
    assert f"rebase_continue_tree={'1' * 40}" in message
    assert f"merge_commit_parent={'e' * 40}" in message
    assert "ralph --resume" in message
    assert "no preserved copy yet" not in message
    assert "the run continues without waiting on a person" not in message


def test_terminal_operator_message_states_nothing_to_preserve_on_a_clean_worktree(
    tmp_path: Path,
) -> None:
    ledger = _exhausted_ledger(tmp_path)
    git = _FakePlumbing(changed=())

    with _captured_warnings() as warnings:
        escalate_record_fact_outcome(
            tmp_path,
            _record(),
            RecordFactOutcome.DIAGNOSTIC_BUDGET_SPENT,
            reason="diagnostic budget spent",
            ledger=ledger,
            git=git,
            fs=_FakeQuarantineFs(),
            clock=FakeClock(),
            state_dir=tmp_path / ".agent",
        )

    message = next(entry for entry in warnings if "Integration ladder terminal state:" in entry)
    assert "preserved copy: nothing to preserve at HEAD abc123" in message
    assert not any(call.startswith(_DESTRUCTIVE_GIT_CALLS) for call in git.calls), git.calls


def test_terminal_operator_message_names_the_real_preserved_identity(tmp_path: Path) -> None:
    ledger = _exhausted_ledger(tmp_path)
    git = _FakePlumbing()

    with _captured_warnings() as warnings:
        escalate_record_fact_outcome(
            tmp_path,
            _record(),
            RecordFactOutcome.DIAGNOSTIC_BUDGET_SPENT,
            reason="diagnostic budget spent",
            ledger=ledger,
            git=git,
            fs=_FakeQuarantineFs(),
            clock=FakeClock(),
            state_dir=tmp_path / ".agent",
        )

    message = next(entry for entry in warnings if "Integration ladder terminal state:" in entry)
    assert "preserved copy: refs/ralph-backup/fake" in message
    assert "no preserved copy yet" not in message
    assert ledger.read().ladder_evidence["preserved:alternate_preservation"] == (
        "refs/ralph-backup/fake"
    )


def test_non_terminal_escalation_names_a_real_preserved_copy(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    git = _FakePlumbing()

    with _captured_warnings() as warnings:
        escalate_record_fact_outcome(
            tmp_path,
            _record(),
            RecordFactOutcome.STALE_INTENT,
            reason="stale retained intent",
            ledger=ledger,
            git=git,
            fs=_FakeQuarantineFs(),
            clock=FakeClock(),
            state_dir=tmp_path / ".agent",
        )

    message = next(entry for entry in warnings if "escalated autonomously" in entry)
    assert "preserved copy: refs/ralph-backup/fake" in message
    assert "no preserved copy yet" not in message


@pytest.mark.parametrize(
    ("git", "clause"),
    [
        (
            _FakePlumbing(commit_ref=None, readable_refs=frozenset(), fail_patch=True),
            "the uncommitted changes are not preserved in any durable copy",
        ),
        (
            _FakePlumbing(changed_unreadable=True),
            "none, because git could not list the uncommitted changes",
        ),
    ],
)
def test_an_older_copy_is_not_named_when_the_new_one_failed(
    tmp_path: Path, git: _FakePlumbing, clause: str
) -> None:
    ledger = _ledger(tmp_path)
    evidence = {
        "preserved:alternate_preservation": "refs/ralph-backup/earlier",
        "preserved:quarantine": "earlier-folder",
    }
    ledger.persist(replace(ledger.read(), ladder_evidence=evidence))

    with _captured_warnings() as warnings:
        escalate_record_fact_outcome(
            tmp_path,
            _record(),
            RecordFactOutcome.STALE_INTENT,
            reason="stale retained intent",
            ledger=ledger,
            git=git,
            fs=_FakeQuarantineFs(),
            clock=FakeClock(),
            state_dir=tmp_path / ".agent",
        )

    message = next(entry for entry in warnings if "escalated autonomously" in entry)
    assert f"preserved copy: {clause}" in message
    assert "earlier" not in message


def test_reset_capable_rung_creates_the_preserved_copy_before_the_reset(
    tmp_path: Path,
) -> None:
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

    assert result.outcome == "succeeded"
    order = [call for call in git.calls if call in ("commit_dirt", "restore_tree_to_head")]
    assert order == ["commit_dirt", "restore_tree_to_head"]
    assert ledger.read().ladder_evidence["preserved:alternate_preservation"] == (
        "refs/ralph-backup/fake"
    )


def test_reset_capable_rung_is_refused_when_no_preserved_copy_can_be_created(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path)
    git = _FakePlumbing(commit_ref=None, readable_refs=frozenset(), fail_patch=True)

    result = run_ladder_rung(
        CleanupLadderRung.QUARANTINE,
        root=tmp_path,
        ledger=ledger,
        git=git,
        fs=_FakeQuarantineFs(),
        clock=FakeClock(),
        state_dir=tmp_path / ".agent",
        paths=("src/locked.py",),
    )

    assert result.outcome == "failed"
    assert result.reason.startswith("failed:no-preserved-copy:")
    assert "restore_tree_to_head" not in git.calls
    assert "preserved:alternate_preservation" not in ledger.read().ladder_evidence


def test_an_older_copy_in_the_ledger_does_not_replace_a_new_one(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)

    def _copy(ref: str) -> str | None:
        return ensure_preserved_copy(
            tmp_path,
            ledger=ledger,
            git=_FakePlumbing(commit_ref=ref),
            fs=_FakeQuarantineFs(),
            state_dir=tmp_path / ".agent",
        ).preserved_ref

    assert _copy("refs/ralph-backup/old") == "refs/ralph-backup/old"
    assert _copy("refs/ralph-backup/new") == "refs/ralph-backup/new"
    assert ledger.read().ladder_evidence["preserved:alternate_preservation"] == (
        "refs/ralph-backup/new"
    )


def test_unchanged_retained_facts_end_in_exactly_one_terminal_round(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _exhausted_ledger(tmp_path)
    record = IntegrationRecord.model_validate(
        {
            "phase": "integrating",
            "target": "main",
            "pre_feature_sha": "a" * 40,
            "pre_target_sha": "b" * 40,
            "integrated_feature_sha": "c" * 40,
            "merge_commit_repair_attempts": run_loop.diagnostic_repair_attempt_cap(),
            "diagnostic_evidence": (("integration.diagnostic", "held"),),
        }
    )
    write_record(tmp_path, record)
    state = PipelineState(
        phase="development",
        rebase=RebaseState(
            last_outcome=RebaseOutcomeKind.CONFLICT,
            last_reason="unresolved shared.txt",
            resolution_exhausted=True,
            conflict_strategies_tried=("rebase_resolver: unresolved shared.txt",),
        ),
    )
    resolver_calls: list[str] = []
    monkeypatch.setattr(
        run_loop,
        "run_integration_conflict_resolution",
        lambda *_args, **_kwargs: resolver_calls.append("resolver") or False,
    )
    outcome_log = run_loop.new_integration_outcome_log()
    monkeypatch.setattr(run_loop, "integration_outcome_log", lambda: outcome_log)
    ctx = cast(
        "run_loop.LoopContext",
        SimpleNamespace(
            hooks=RetryDiagnosticHooks(save_checkpoint=lambda *_args: None),
            workspace_scope=WorkspaceScope(tmp_path),
            latest_state=[state],
            config=UnifiedConfig(),
            policy_bundle=SimpleNamespace(
                pipeline=PipelinePolicy(
                    entry_phase="development",
                    phases={
                        "development": PhaseDefinition(
                            drain="development",
                            transitions=PhaseTransition(on_success="complete"),
                        )
                    },
                ),
                agents=AgentsPolicy(),
            ),
            registry=SimpleNamespace(get=lambda _agent: None),
            active_display=SimpleNamespace(emit_warn_line=lambda *_args: None),
            display_context=None,
            controller=None,
            pipeline_deps=SimpleNamespace(),
            _session_handoff_dispatched=False,
            sleep=lambda _seconds: None,
        ),
    )

    with _captured_records() as captured:
        wait_for_integration_retry(state, ctx)
        after_first_round = len(captured)
        run_loop.dispatch_retained_handoff(ctx, "integration retained")
        after_second_round = len(captured)
        ctx._session_handoff_dispatched = False
        wait_for_integration_retry(state, ctx)

    terminal = [
        message for _level, message in captured if "Integration ladder terminal state:" in message
    ]
    critical = [level for level, _message in captured if level == "CRITICAL"]
    assert len(terminal) == 1, captured
    assert len(critical) == 1, captured
    assert not any(
        level == "CRITICAL" for level, _message in captured[after_first_round:after_second_round]
    ), captured
    assert not any(level == "CRITICAL" for level, _message in captured[after_second_round:]), (
        captured
    )
    assert resolver_calls == [], captured
    assert _evidence(tmp_path)["rung:last_resort_recovery"] == LAST_RESORT_TERMINAL_NO_SIGNATURE
    assert LAST_RESORT_TERMINAL_NO_SIGNATURE in terminal[0]


def test_a_copy_of_the_same_commits_is_not_answered_from_an_earlier_one(tmp_path: Path) -> None:
    def _copy(ref: str) -> str | None:
        return run_ladder_rung(
            CleanupLadderRung.ALTERNATE_PRESERVATION,
            root=tmp_path,
            ledger=_ledger(tmp_path),
            git=_FakePlumbing(commit_ref=ref),
            fs=_FakeQuarantineFs(),
            clock=FakeClock(),
            state_dir=tmp_path / ".agent",
            feature_tip="abc123",
        ).preserved_ref

    assert _copy("refs/ralph-backup/first") == "refs/ralph-backup/first"
    assert _copy("refs/ralph-backup/newer") == "refs/ralph-backup/newer"
