from __future__ import annotations

import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from git.exc import GitCommandError
from loguru import logger

from ralph.config.models import UnifiedConfig
from ralph.git.lock_recovery import LockHolderCheck
from ralph.pipeline import IntegrationAction
from ralph.pipeline import auto_integrate_catchup as catchup
from ralph.pipeline.auto_integrate_record import IntegrationRecord, write_record
from ralph.pipeline.catchup_local_copies import LocalCopies
from ralph.pipeline.integration_attempt_ledger import AttemptLedger, AttemptLedgerState
from ralph.pipeline.integration_decision import EscalationRung
from ralph.pipeline.integration_owner import RecordFactOutcome
from ralph.process.manager import (
    ManagedProcessOutputLimitExceededError,
    ProcessTerminationError,
)
from tests._fake_git_env import LIVE_OWNER, STALE_OWNER, SimulatedGitEnvironment

if TYPE_CHECKING:
    from collections.abc import Iterator

_TARGET_SHA = "b" * 40
_HEAD_SHA = "a" * 40
_TARGET = "main"
_HEAD = "feature"


def _config() -> UnifiedConfig:
    return UnifiedConfig.model_validate(
        {"general": {"auto_integrate_enabled": True, "auto_integrate_remote_enabled": False}}
    )


def _ledger(tmp_path: Path) -> AttemptLedger:
    return AttemptLedger(tmp_path, ledger_path=tmp_path / ".agent" / "catchup-ledger.json")


class _FakeCommit:
    def __init__(self, sha: str) -> None:
        self.hexsha = sha


class _FakeHead:
    def __init__(self, name: str, sha: str) -> None:
        self.name = name
        self.commit = _FakeCommit(sha)


class _FakeBranch:
    name = _HEAD


class _FakeGit:
    def status(self, *_args: object, **_kwargs: object) -> str:
        return ""


class _FakeRepo:
    def __init__(self, root: Path, *_args: object, **_kwargs: object) -> None:
        self.git_dir = root / ".git"
        self.common_dir = root / ".git"
        self.active_branch = _FakeBranch()
        self.git = _FakeGit()
        self.heads = [_FakeHead(_TARGET, _TARGET_SHA), _FakeHead(_HEAD, _HEAD_SHA)]

    def commit(self, sha: str) -> _FakeCommit:
        return _FakeCommit(sha)

    def is_ancestor(self, _ancestor: _FakeCommit, _descendant: _FakeCommit) -> bool:
        return True

    def close(self) -> None:
        pass


class _LockEnvironment:
    def __init__(self, state: SimulatedGitEnvironment) -> None:
        self._state = state

    def candidates(self, *_dirs: Path, **_options: bool) -> list[Path]:
        return [Path(name) for name in self._state.locks]

    def check(self, lock_path: Path, _git_dir: Path, _common_dir: Path) -> LockHolderCheck:
        owner = self._state.locks.get(lock_path.name)
        if owner == STALE_OWNER:
            return LockHolderCheck("dead")
        if owner == LIVE_OWNER:
            return LockHolderCheck("live")
        return LockHolderCheck("unknown")

    def remove(self, lock_path: Path, _identity: tuple[int, int, int] | None) -> bool:
        self._state.locks.pop(lock_path.name, None)
        return True


def _install_seams(
    monkeypatch: pytest.MonkeyPatch,
    state: SimulatedGitEnvironment,
    *,
    merge_fault: BaseException | None = None,
) -> list[str]:
    merges: list[str] = []
    locks = _LockEnvironment(state)

    def _merge(_root: Path, sha: str) -> bool:
        merges.append(sha)
        if merge_fault is not None:
            raise merge_fault
        return True

    def _identity(_lock_path: Path) -> tuple[int, int, int]:
        return (1, 2, 3)

    monkeypatch.setattr(catchup, "Repo", _FakeRepo)
    monkeypatch.setattr(catchup, "fast_forward_via_worktree", _merge)
    monkeypatch.setattr(catchup, "find_local_copies", lambda *_args: LocalCopies())
    monkeypatch.setattr(catchup, "is_lease_held", lambda _root: state.agent_active)
    monkeypatch.setattr(
        catchup,
        "try_acquire_lease",
        lambda *_args, **_kwargs: None if state.agent_active else object(),
    )
    monkeypatch.setattr(catchup, "end_agent_lease", lambda _lease: None)
    monkeypatch.setattr(catchup, "git_lock_candidates", locks.candidates)
    monkeypatch.setattr(catchup, "check_lock_holder", locks.check)
    monkeypatch.setattr(catchup, "lock_identity", _identity)
    monkeypatch.setattr(catchup, "unlink_if_unchanged", locks.remove)
    return merges


def _capture_warnings(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    messages: list[str] = []

    def _record(message: str, *args: object, **_kwargs: object) -> None:
        messages.append(message.format(*args) if args else message)

    monkeypatch.setattr(logger, "warning", _record)
    return messages


def _tick(state: SimulatedGitEnvironment, ledger: AttemptLedger, root: Path) -> str:
    return catchup.attempt_catchup_fast_forward(
        _config(),
        root,
        target=_TARGET,
        ledger=ledger,
        clock=state.clock,
    )


@pytest.mark.usefixtures("no_open_operation")
def test_agent_active_refuses_without_mutation_and_names_the_observation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state = SimulatedGitEnvironment()
    state.agent_active = True
    merges = _install_seams(monkeypatch, state)
    warnings = _capture_warnings(monkeypatch)
    debugs: list[str] = []
    monkeypatch.setattr(
        logger,
        "debug",
        lambda message, *args, **_kw: debugs.append(message.format(*args) if args else message),
    )
    ledger = _ledger(tmp_path)

    outcome = _tick(state, ledger, tmp_path)

    assert outcome == catchup.CATCHUP_REFUSED_AGENT_ACTIVE
    assert merges == []
    assert ledger.read().repeat_counts == {}
    assert not [message for message in warnings if "deferred" in message], warnings
    deferred = [message for message in debugs if "deferred" in message]
    assert deferred, debugs
    assert f"target={_TARGET}@{_TARGET_SHA}" in deferred[0]
    assert f"head={_HEAD}@{_HEAD_SHA}" in deferred[0]


@pytest.mark.usefixtures("no_open_operation")
def test_repeated_timeouts_charge_the_budget_once_per_attempt_then_escalate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state = SimulatedGitEnvironment()
    merges = _install_seams(
        monkeypatch,
        state,
        merge_fault=subprocess.TimeoutExpired(["git", "merge"], 120.0),
    )
    ledger = _ledger(tmp_path)

    outcomes = [_tick(state, ledger, tmp_path) for _ in range(3)]

    assert len(merges) == 2, "the identical merge must not be retried a third time"
    assert all(catchup.CATCHUP_TIMEOUT in outcome for outcome in outcomes[:2])
    assert outcomes[2].startswith(catchup.CATCHUP_LADDER_ESCALATED)
    assert f"target={_TARGET}@{_TARGET_SHA}" in outcomes[2]
    durable = ledger.read()
    assert sum(durable.repeat_counts.values()) == 2
    assert durable.rung is EscalationRung.DISPATCH_RESOLVER


@pytest.mark.usefixtures("no_open_operation")
def test_stale_lock_from_a_killed_child_is_recovered_before_the_mutation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state = SimulatedGitEnvironment()
    state.leave_stale_lock("index.lock")
    merges = _install_seams(monkeypatch, state)

    outcome = _tick(state, _ledger(tmp_path), tmp_path)

    assert "index.lock" not in state.locks
    assert merges == [_TARGET_SHA]
    assert outcome == catchup.CATCHUP_FAST_FORWARDED


@pytest.mark.usefixtures("no_open_operation")
@pytest.mark.parametrize(
    ("owner", "expected"),
    [(LIVE_OWNER, catchup.CATCHUP_LOCK_HELD), ("uncertain", catchup.CATCHUP_LOCK_UNKNOWN)],
)
def test_live_or_uncertain_lock_is_kept_and_the_tick_backs_off(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    owner: str,
    expected: str,
) -> None:
    state = SimulatedGitEnvironment()
    state.locks["index.lock"] = owner
    merges = _install_seams(monkeypatch, state)
    before = state.clock.now()

    outcome = _tick(state, _ledger(tmp_path), tmp_path)

    assert "index.lock" in state.locks
    assert merges == []
    assert outcome.startswith(expected)
    assert "index.lock" in outcome
    assert state.clock.now() > before


def test_no_progress_window_surfaces_a_visible_stall_state(tmp_path: Path) -> None:
    state = SimulatedGitEnvironment()
    outcome = f"{catchup.CATCHUP_TIMEOUT}; target={_TARGET}@{_TARGET_SHA}; head={_HEAD}@{_HEAD_SHA}"
    waits: Iterator[bool] = iter((False, True))

    def _wait(_interval: float) -> bool:
        state.clock.sleep(6.0)
        return next(waits)

    worker = catchup.AutoIntegrateCatchupWorker(
        _config(),
        tmp_path,
        tick=lambda: outcome,
        wait=_wait,
        clock=state.clock,
        stall_window_seconds=5.0,
    )

    worker.run()

    stall = worker.stall_state
    assert stall is not None
    assert stall.cause == outcome
    assert stall.elapsed_seconds >= stall.window_seconds


def _spy_seam(
    monkeypatch: pytest.MonkeyPatch,
    verdict: IntegrationAction | RecordFactOutcome,
) -> list[dict[str, object]]:
    calls: list[dict[str, object]] = []

    def _spy(root: Path, **kwargs: object) -> IntegrationAction | RecordFactOutcome:
        calls.append({"root": root, **kwargs})
        return verdict

    monkeypatch.setattr(catchup, "decide_seam_action", _spy)
    return calls


def test_tick_asks_the_owner_seam_with_the_remote_and_the_loaded_record(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state = SimulatedGitEnvironment()
    merges = _install_seams(monkeypatch, state)
    calls = _spy_seam(monkeypatch, IntegrationAction.WAIT_FOR_BOUNDED_RETRY)
    (tmp_path / ".git").mkdir()
    record = IntegrationRecord(
        phase="integrating",
        target=_TARGET,
        pre_feature_sha=_HEAD_SHA,
        pre_target_sha=_TARGET_SHA,
    )
    write_record(tmp_path, record)

    outcome = catchup.attempt_catchup_fast_forward(
        _config(),
        tmp_path,
        target=_TARGET,
        remote="upstream",
        ledger=_ledger(tmp_path),
        clock=state.clock,
    )

    assert outcome == catchup.CATCHUP_FAST_FORWARDED
    assert merges == [_TARGET_SHA]
    assert len(calls) == 1
    seam_kwargs = calls[0]
    assert seam_kwargs["root"] == tmp_path
    assert seam_kwargs["remote"] == "upstream"
    assert seam_kwargs["target"] == _TARGET
    assert seam_kwargs["agent_active"] is False
    passed_record = seam_kwargs["record"]
    assert isinstance(passed_record, IntegrationRecord)
    assert passed_record.target == _TARGET


def test_tick_seam_remote_falls_back_to_the_configured_remote_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state = SimulatedGitEnvironment()
    _install_seams(monkeypatch, state)
    calls = _spy_seam(monkeypatch, IntegrationAction.WAIT_FOR_BOUNDED_RETRY)
    (tmp_path / ".git").mkdir()
    config = UnifiedConfig.model_validate(
        {
            "general": {
                "auto_integrate_enabled": True,
                "auto_integrate_remote_enabled": False,
                "auto_integrate_remote": "fork",
            }
        }
    )

    outcome = catchup.attempt_catchup_fast_forward(
        config,
        tmp_path,
        target=_TARGET,
        ledger=_ledger(tmp_path),
        clock=state.clock,
    )

    assert outcome == catchup.CATCHUP_FAST_FORWARDED
    assert len(calls) == 1
    assert calls[0]["remote"] == "fork"


def test_owner_seam_refusal_blocks_the_merge_without_a_ledger_charge(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state = SimulatedGitEnvironment()
    merges = _install_seams(monkeypatch, state)
    _spy_seam(monkeypatch, RecordFactOutcome.STALE_INTENT)
    (tmp_path / ".git").mkdir()
    ledger = _ledger(tmp_path)

    outcome = catchup.attempt_catchup_fast_forward(
        _config(),
        tmp_path,
        target=_TARGET,
        ledger=ledger,
        clock=state.clock,
    )

    assert merges == []
    assert outcome.startswith(catchup.CATCHUP_REFUSED)
    assert RecordFactOutcome.STALE_INTENT.value in outcome
    assert ledger.read().repeat_counts == {}


class _BrokenLedger(AttemptLedger):
    def __init__(self, fault: BaseException) -> None:
        super().__init__(Path("/nonexistent-workspace"))
        self._fault = fault

    def read(self) -> AttemptLedgerState:
        raise self._fault

    def charge(self, signature: str, action: str, *, is_unknown: bool) -> AttemptLedgerState:
        raise self._fault


class _SwitchableLedger(AttemptLedger):
    def __init__(self, root: Path, fault: BaseException) -> None:
        super().__init__(root, ledger_path=root / ".agent" / "switchable-ledger.json")
        self._fault = fault
        self.broken = False

    def read(self) -> AttemptLedgerState:
        if self.broken:
            raise self._fault
        return super().read()

    def charge(self, signature: str, action: str, *, is_unknown: bool) -> AttemptLedgerState:
        if self.broken:
            raise self._fault
        return super().charge(signature, action, is_unknown=is_unknown)


def _tick_with_budget(
    state: SimulatedGitEnvironment,
    ledger: AttemptLedger,
    root: Path,
    budget: catchup.CatchupLedgerFailureBudget,
) -> str:
    return catchup.attempt_catchup_fast_forward(
        _config(),
        root,
        target=_TARGET,
        ledger=ledger,
        clock=state.clock,
        ledger_failure_budget=budget,
    )


@pytest.mark.usefixtures("no_open_operation")
def test_ledger_read_failure_refuses_the_mutation_with_a_typed_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state = SimulatedGitEnvironment()
    merges = _install_seams(monkeypatch, state)
    ledger = _BrokenLedger(OSError("ledger store gone"))
    budget = catchup.CatchupLedgerFailureBudget()
    before = state.clock.now()

    outcome = _tick_with_budget(state, ledger, tmp_path, budget)

    assert outcome.startswith(catchup.CATCHUP_LEDGER_UNAVAILABLE)
    assert f"target={_TARGET}@{_TARGET_SHA}" in outcome
    assert merges == [], "a ledger failure must never proceed unledgered"
    assert state.clock.now() > before, "the failure must cost a bounded backoff"
    assert budget.consecutive_failures == 1


@pytest.mark.usefixtures("no_open_operation")
def test_ledger_failures_escalate_to_the_ladder_once_the_bound_trips(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state = SimulatedGitEnvironment()
    merges = _install_seams(monkeypatch, state)
    ledger = _BrokenLedger(OSError("ledger store gone"))
    budget = catchup.CatchupLedgerFailureBudget()

    first = _tick_with_budget(state, ledger, tmp_path, budget)
    second = _tick_with_budget(state, ledger, tmp_path, budget)

    assert first.startswith(catchup.CATCHUP_LEDGER_UNAVAILABLE)
    assert second.startswith(catchup.CATCHUP_LADDER_ESCALATED)
    assert catchup.CATCHUP_LEDGER_UNAVAILABLE in second
    assert f"target={_TARGET}@{_TARGET_SHA}" in second
    assert merges == []
    assert budget.consecutive_failures == 2


@pytest.mark.usefixtures("no_open_operation")
def test_ledger_failures_reset_after_a_successful_charge(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state = SimulatedGitEnvironment()
    merges = _install_seams(monkeypatch, state)
    ledger = _SwitchableLedger(tmp_path, OSError("ledger store gone"))
    budget = catchup.CatchupLedgerFailureBudget()

    ledger.broken = True
    first = _tick_with_budget(state, ledger, tmp_path, budget)
    ledger.broken = False
    healed = _tick_with_budget(state, ledger, tmp_path, budget)
    ledger.broken = True
    third = _tick_with_budget(state, ledger, tmp_path, budget)

    assert first.startswith(catchup.CATCHUP_LEDGER_UNAVAILABLE)
    assert healed == catchup.CATCHUP_FAST_FORWARDED
    assert merges == [_TARGET_SHA]
    assert third.startswith(catchup.CATCHUP_LEDGER_UNAVAILABLE)
    assert "attempts=1" in third, "a healed ledger must reset the failure count"


@pytest.mark.usefixtures("no_open_operation")
def test_a_ledger_outage_never_stops_the_catchup_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state = SimulatedGitEnvironment()
    merges = _install_seams(monkeypatch, state)
    warnings = _capture_warnings(monkeypatch)
    ledger = _BrokenLedger(OSError("ledger store gone"))
    waits: Iterator[bool] = iter((False, False, True))

    worker = catchup.AutoIntegrateCatchupWorker(
        _config(),
        tmp_path,
        ledger=ledger,
        clock=state.clock,
        wait=lambda _interval: next(waits),
    )

    worker.run()

    named = [message for message in warnings if "tick failed" in message]
    assert len(named) == 2, "both ticks ran: the outage must never stop the run"
    assert any(catchup.CATCHUP_LEDGER_UNAVAILABLE in message for message in named)
    assert any(
        message.startswith("auto_integrate catch-up tick failed: ladder:") for message in named
    )
    assert merges == []


def test_a_settled_tick_never_reports_a_stall(tmp_path: Path) -> None:
    state = SimulatedGitEnvironment()
    waits: Iterator[bool] = iter((False, True))

    def _wait(_interval: float) -> bool:
        state.clock.sleep(600.0)
        return next(waits)

    worker = catchup.AutoIntegrateCatchupWorker(
        _config(),
        tmp_path,
        tick=lambda: catchup.CATCHUP_UP_TO_DATE,
        wait=_wait,
        clock=state.clock,
        stall_window_seconds=5.0,
    )

    worker.run()

    assert worker.stall_state is None


def test_a_diverged_branch_is_explained_once_and_not_called_a_stall(tmp_path: Path) -> None:
    state = SimulatedGitEnvironment()
    waits: Iterator[bool] = iter((False, False, False, True))
    messages: list[str] = []

    def _wait(_interval: float) -> bool:
        state.clock.sleep(6.0)
        return next(waits)

    worker = catchup.AutoIntegrateCatchupWorker(
        _config(),
        tmp_path,
        tick=lambda: catchup.CATCHUP_DIVERGED,
        wait=_wait,
        clock=state.clock,
        stall_window_seconds=5.0,
    )
    sink = logger.add(messages.append, level="INFO", format="{level} {message}")
    try:
        worker.run()
    finally:
        logger.remove(sink)

    notices = [message for message in messages if "catch-up" in message]
    assert len(notices) == 1
    assert notices[0].startswith("INFO ")
    assert "STALLED" not in notices[0]
    assert "No action is needed" in notices[0]
    assert "after this phase" in notices[0]


def _remote_config() -> UnifiedConfig:
    return UnifiedConfig.model_validate(
        {"general": {"auto_integrate_enabled": True, "auto_integrate_remote_enabled": True}}
    )


class _FailingRefreshRemote:
    def __init__(self, failure: BaseException) -> None:
        self._failure = failure
        self.refreshes = 0

    def refresh_target(
        self, repo_root: Path, target: str, *, remote: str, timeout_seconds: float
    ) -> str:
        del repo_root, target, remote, timeout_seconds
        self.refreshes += 1
        raise self._failure


_RUN_GIT_FAILURES: tuple[tuple[BaseException, str], ...] = (
    (subprocess.TimeoutExpired(["git", "fetch"], 30.0), catchup.CATCHUP_TIMEOUT),
    (TimeoutError("fetch deadline passed"), catchup.CATCHUP_TIMEOUT),
    (ProcessTerminationError(4242, 4242, reason="git fetch was killed"), catchup.CATCHUP_KILLED),
    (subprocess.CalledProcessError(128, ["git", "fetch"]), catchup.CATCHUP_DEFEDITELY_FAILED),
    (OSError("git could not start"), catchup.CATCHUP_UNKNOWN),
    (
        ManagedProcessOutputLimitExceededError(output_limit_bytes=1, stdout=b"", stderr=b""),
        catchup.CATCHUP_UNKNOWN,
    ),
    (GitCommandError("fetch", 128), catchup.CATCHUP_DEFEDITELY_FAILED),
)


_ESCAPING_FETCH_FAILURES: tuple[tuple[BaseException, str], ...] = (
    (subprocess.TimeoutExpired(["git", "fetch"], 30.0), catchup.CATCHUP_TIMEOUT),
    (subprocess.CalledProcessError(128, ["git", "fetch"]), catchup.CATCHUP_DEFEDITELY_FAILED),
)


@pytest.mark.parametrize(("failure", "outcome"), _ESCAPING_FETCH_FAILURES)
def test_a_failing_remote_fetch_during_publication_never_stops_the_catchup_run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_git_repo: Path,
    failure: BaseException,
    outcome: str,
) -> None:
    warnings = _capture_warnings(monkeypatch)
    remote = _FailingRefreshRemote(failure)
    ticks: list[str] = []
    waits: Iterator[bool] = iter((False, False, True))

    def _tick() -> str:
        ticks.append(catchup.CATCHUP_UP_TO_DATE)
        return catchup.CATCHUP_UP_TO_DATE

    worker = catchup.AutoIntegrateCatchupWorker(
        _remote_config(),
        tmp_git_repo,
        remote_client=remote,
        tick=_tick,
        wait=lambda _interval: next(waits),
    )

    worker.run()

    assert len(ticks) == 2, "a publication failure must never end the catch-up run"
    assert remote.refreshes == 2
    failures = [message for message in warnings if "publication tick failed" in message]
    assert len(failures) == 2
    assert all(f"publication tick failed: {outcome}:" in message for message in failures)


@pytest.mark.parametrize(("failure", "outcome"), _RUN_GIT_FAILURES)
def test_every_git_failure_a_tick_raises_is_recorded_and_never_stops_the_run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failure: BaseException,
    outcome: str,
) -> None:
    warnings = _capture_warnings(monkeypatch)
    ticks: list[int] = []
    waits: Iterator[bool] = iter((False, False, True))

    def _tick() -> str:
        ticks.append(1)
        raise failure

    worker = catchup.AutoIntegrateCatchupWorker(
        _config(),
        tmp_path,
        tick=_tick,
        wait=lambda _interval: next(waits),
    )

    worker.run()

    assert len(ticks) == 2, "a failing tick must never end the catch-up run"
    failures = [message for message in warnings if "catch-up tick failed" in message]
    assert len(failures) == 2
    assert all(f"tick failed: {outcome}:" in message for message in failures)
