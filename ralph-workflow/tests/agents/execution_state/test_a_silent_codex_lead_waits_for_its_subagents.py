from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

import pytest

from ralph.agents.execution_state import AgentExecutionState, strategy_for_transport
from ralph.agents.execution_state.codex_session_files import CodexSessionFiles
from ralph.agents.idle_watchdog import (
    CorroborationSnapshot,
    IdleWatchdog,
    TimeoutPolicy,
    WatchdogFireReason,
    WatchdogVerdict,
)
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport
from ralph.process.child_liveness import ChildLivenessRegistry, classify_child_snapshot
from ralph.process.liveness import FakeLivenessProbe
from ralph.timeout_defaults import IDLE_TIMEOUT_SECONDS
from tests.fake_handle import _FakeHandle

if TYPE_CHECKING:
    from pathlib import Path

_CHILD = "01a2bb95-0e23-7881-abeb-5af3e6dcb4f4"
_FOREIGN = "01a2bb9e-e57b-75c3-8abe-02a066d46d4c"
_EPOCH = 1_798_000_000.0
_WRITES_OF_A_REAL_STOPPED_RUN = (0, 1, 2, 3, 37, 46, 177, 178, 179, 181, 251)


def _item(event: str, **item: object) -> str:
    return json.dumps({"type": event, "item": {"id": "item_1", **item}})


def _spawn(thread_id: str) -> str:
    return _item(
        "item.completed",
        type="collab_tool_call",
        tool="spawn_agent",
        receiver_thread_ids=[thread_id],
        agents_states={},
        status="completed",
    )


_LAST_WORDS = _item("item.completed", type="agent_message", text="Waiting for the explorer.")
_LAST_TOOL_RESULT = _item("item.completed", type="tool_call", tool="exec")


def _session_file(home: Path, thread_id: str) -> Path:
    folder = home / "sessions" / "2026" / "12" / "27"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"rollout-2026-12-27T23-37-17-{thread_id}.jsonl"


def _write(file: Path, at: float) -> None:
    with file.open("a", encoding="utf-8") as stream:
        stream.write("{}\n")
    os.utime(file, (_EPOCH + at, _EPOCH + at))


def _silent_lead_stopped_at(
    home: Path,
    *,
    last_line: str,
    writes: frozenset[int],
    writer: str = _CHILD,
    horizon: int = 900,
) -> tuple[int, WatchdogFireReason | None] | None:
    clock = FakeClock()
    registry = ChildLivenessRegistry(
        progress_ttl=45.0,
        heartbeat_ttl=15.0,
        stale_label_ttl=10.0,
        exit_reconcile=5.0,
        now=clock.monotonic,
    )
    strategy = strategy_for_transport(AgentTransport.CODEX, registry=registry)
    strategy.watch_session_home(
        home, clock=lambda: _EPOCH + clock.monotonic(), monotonic=clock.monotonic
    )

    def corroborate() -> CorroborationSnapshot:
        return CorroborationSnapshot(
            alive_by=classify_child_snapshot(registry.snapshot("")).alive_by,
            children_working=strategy.children_are_working(),
            seconds_since_child_progress=strategy.seconds_since_child_progress(),
        )

    watchdog = IdleWatchdog(
        TimeoutPolicy(idle_timeout_seconds=IDLE_TIMEOUT_SECONDS), clock, corroborator=corroborate
    )
    watchdog.record_invocation_start()
    strategy.observe_line(_spawn(_CHILD))
    if last_line == _LAST_TOOL_RESULT:
        watchdog.record_tool_result_activity()
    else:
        watchdog.record_activity()
    file = _session_file(home, writer)
    for second in range(horizon + 1):
        if second in writes:
            _write(file, second)
        verdict = watchdog.evaluate(
            classify_quiet=lambda: strategy.classify_quiet(
                _FakeHandle(has_descendants=False), FakeLivenessProbe(active=False)
            )
        )
        if verdict == WatchdogVerdict.FIRE:
            return second, watchdog.last_fire_reason
        clock.advance(1.0)
    return None


_BOTH_SILENCE_STOPS = pytest.mark.parametrize(
    ("last_line", "reason"),
    [
        (_LAST_WORDS, WatchdogFireReason.NO_OUTPUT_DEADLINE),
        (_LAST_TOOL_RESULT, WatchdogFireReason.STALLED_AFTER_TOOL_RESULT),
    ],
)


@_BOTH_SILENCE_STOPS
def test_a_lead_is_not_stopped_while_its_subagent_works_for_15_minutes(
    tmp_path: Path, last_line: str, reason: WatchdogFireReason
) -> None:
    del reason
    every_two_minutes = frozenset(range(0, 901, 120))

    assert _silent_lead_stopped_at(tmp_path, last_line=last_line, writes=every_two_minutes) is None


@_BOTH_SILENCE_STOPS
def test_a_lead_whose_subagents_wrote_as_in_a_really_stopped_run_goes_on(
    tmp_path: Path, last_line: str, reason: WatchdogFireReason
) -> None:
    writes = frozenset(_WRITES_OF_A_REAL_STOPPED_RUN)

    stopped = _silent_lead_stopped_at(tmp_path, last_line=last_line, writes=writes)

    assert stopped is not None
    second, fired = stopped
    assert fired == reason
    assert second == pytest.approx(max(writes) + IDLE_TIMEOUT_SECONDS, abs=5)


@_BOTH_SILENCE_STOPS
@pytest.mark.parametrize("writer", [_CHILD, _FOREIGN])
def test_a_quiet_subagent_or_a_foreign_session_does_not_hold_off_the_stop(
    tmp_path: Path, last_line: str, reason: WatchdogFireReason, writer: str
) -> None:
    writes = frozenset({0}) if writer == _CHILD else frozenset(range(900))

    stopped = _silent_lead_stopped_at(tmp_path, last_line=last_line, writes=writes, writer=writer)

    assert stopped is not None
    second, fired = stopped
    assert fired == reason
    assert second == pytest.approx(IDLE_TIMEOUT_SECONDS, abs=5)


def _files(home: Path, clock: FakeClock) -> CodexSessionFiles:
    return CodexSessionFiles(
        home, clock=lambda: _EPOCH + clock.monotonic(), monotonic=clock.monotonic
    )


def _seconds_after_refresh(files: CodexSessionFiles, clock: FakeClock, name: str) -> float | None:
    clock.advance(1.0)
    files.refresh([name])
    return files.seconds_since_progress()


def test_a_session_file_that_appears_late_moves_or_vanishes_gives_no_false_signal(
    tmp_path: Path,
) -> None:
    clock = FakeClock()
    files = _files(tmp_path, clock)
    assert _seconds_after_refresh(files, clock, _CHILD) is None

    file = _session_file(tmp_path, _CHILD)
    _write(file, 2.0)
    assert _seconds_after_refresh(files, clock, _CHILD) == 0.0

    moved = _session_file(tmp_path, _CHILD).parent.parent / "28" / file.name
    moved.parent.mkdir()
    file.rename(moved)
    assert _seconds_after_refresh(files, clock, _CHILD) == 1.0
    assert _seconds_after_refresh(files, clock, _CHILD) == 2.0
    _write(moved, 5.0)
    assert _seconds_after_refresh(files, clock, _CHILD) == 0.0

    moved.unlink()
    assert _seconds_after_refresh(files, clock, _CHILD) == 1.0


@pytest.mark.parametrize("name", ["", "*", "../../../x", "a/b/c/d/e/f"])
def test_an_odd_thread_id_never_selects_a_file(tmp_path: Path, name: str) -> None:
    clock = FakeClock()
    _write(_session_file(tmp_path, _FOREIGN), 1.0)

    assert _seconds_after_refresh(_files(tmp_path, clock), clock, name) is None


def test_a_subagent_reported_as_ended_no_longer_counts(tmp_path: Path) -> None:
    clock = FakeClock()
    files = _files(tmp_path, clock)
    _write(_session_file(tmp_path, _CHILD), 1.0)
    assert _seconds_after_refresh(files, clock, _CHILD) == 0.0

    clock.advance(1.0)
    files.refresh([])

    assert files.seconds_since_progress() is None


def test_a_lead_is_waiting_while_its_subagent_writes_and_no_longer_once_it_reports_the_end(
    tmp_path: Path,
) -> None:
    registry = ChildLivenessRegistry(
        progress_ttl=45.0, heartbeat_ttl=15.0, stale_label_ttl=10.0, exit_reconcile=5.0
    )
    clock = FakeClock()
    strategy = strategy_for_transport(AgentTransport.CODEX, registry=registry)
    strategy.watch_session_home(
        tmp_path, clock=lambda: _EPOCH + clock.monotonic(), monotonic=clock.monotonic
    )
    strategy.observe_line(_spawn(_CHILD))
    _write(_session_file(tmp_path, _CHILD), 0.0)

    def quiet_state() -> AgentExecutionState:
        clock.advance(1.0)
        return strategy.classify_quiet(_FakeHandle(), FakeLivenessProbe(active=False))

    assert quiet_state() is AgentExecutionState.WAITING_ON_CHILD
    assert strategy.seconds_since_child_progress() is not None

    strategy.observe_line(
        _item(
            "item.completed",
            type="collab_tool_call",
            tool="wait",
            receiver_thread_ids=[_CHILD],
            agents_states={_CHILD: {"status": "completed"}},
            status="completed",
        )
    )

    assert quiet_state() is AgentExecutionState.ACTIVE
    assert strategy.seconds_since_child_progress() is None
