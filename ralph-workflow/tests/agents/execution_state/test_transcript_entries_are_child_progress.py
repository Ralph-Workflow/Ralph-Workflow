from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

from ralph.agents.execution_state import AgentExecutionState, strategy_for_transport
from ralph.agents.execution_state.agy_worker_runs import AgyWorkerRuns
from ralph.agents.idle_watchdog import (
    CorroborationSnapshot,
    IdleWatchdog,
    TimeoutPolicy,
    WatchdogFireReason,
    WatchdogVerdict,
)
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport
from ralph.process.child_liveness import AliveBy, ChildLivenessRegistry, classify_child_snapshot
from ralph.process.liveness import FakeLivenessProbe

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_IDLE = 20.0
_WAITING_CEILING = 100.0
_PROGRESS_TTL = 10.0
_SESSION_CEILING = 600.0
_WRITE_EVERY = 5
_TOOL_CALL = {"type": "PLANNER_RESPONSE", "status": "DONE", "tool_calls": [{"name": "read_file"}]}
_FINAL_ANSWER = {"type": "PLANNER_RESPONSE", "status": "DONE", "content": "Findings"}


class _NoProcess:
    def has_live_descendants(self) -> bool:
        return False


def _registry(now: Callable[[], float]) -> ChildLivenessRegistry:
    return ChildLivenessRegistry(
        progress_ttl=_PROGRESS_TTL,
        heartbeat_ttl=_PROGRESS_TTL,
        stale_label_ttl=_PROGRESS_TTL,
        exit_reconcile=5.0,
        now=now,
    )


def _dispatch(transcript: Path, *, conversation: str = "child") -> str:
    subagent = {"conversation_id": conversation, "log_uri": transcript.as_uri()}
    return json.dumps(
        {
            "event": "step_update",
            "step_update": {
                "conversation_id": "lead",
                "state": "DONE",
                "step_type": "subagent",
                "subagent_info": {"subagents": [subagent]},
            },
        }
    )


class _Session:
    def __init__(self, transcript: Path, *, max_session: float | None = _SESSION_CEILING) -> None:
        self.clock = FakeClock(start=1000.0)
        self.transcript = transcript
        self.registry = _registry(self.clock.monotonic)
        self.children = AgyWorkerRuns(self.registry, clock=self.clock.monotonic)
        self.write(_TOOL_CALL)
        self.watchdog = IdleWatchdog(
            TimeoutPolicy(
                idle_timeout_seconds=_IDLE,
                drain_window_seconds=0.0,
                max_waiting_on_child_seconds=_WAITING_CEILING,
                max_waiting_on_child_no_progress_seconds=None,
                max_session_seconds=max_session,
                suspect_waiting_on_child_seconds=None,
                os_descendant_only_ceiling_seconds=None,
                os_descendant_only_suspect_seconds=None,
                no_progress_quiet_seconds=None,
                stuck_job_sub_ceiling_seconds=None,
            ),
            self.clock,
            corroborator=self._corroborate,
        )
        self.watchdog.record_invocation_start()

    def write(self, entry: dict[str, object]) -> None:
        with self.transcript.open("a") as stream:
            stream.write(json.dumps(entry) + "\n")
        now = self.clock.monotonic()
        os.utime(self.transcript, (now, now))

    def alive_by(self) -> AliveBy | None:
        self.children.refresh()
        return classify_child_snapshot(self.registry.snapshot("")).alive_by

    def stopped_after(
        self, *, child_writes_until: float, lead_speaks_every: int | None = None
    ) -> tuple[int, WatchdogFireReason | None]:
        for elapsed in range(1, 2 * int(_SESSION_CEILING)):
            self.clock.advance(1.0)
            if elapsed % _WRITE_EVERY == 0 and elapsed <= child_writes_until:
                self.write(_TOOL_CALL)
            if lead_speaks_every is not None and elapsed % lead_speaks_every == 0:
                self.watchdog.record_activity()
            verdict = self.watchdog.evaluate(classify_quiet=self._classify_quiet)
            if verdict is WatchdogVerdict.FIRE:
                return elapsed, self.watchdog.last_fire_reason
        return 0, None

    def _classify_quiet(self) -> AgentExecutionState:
        self.children.refresh()
        return AgentExecutionState.WAITING_ON_CHILD

    def _corroborate(self) -> CorroborationSnapshot:
        return CorroborationSnapshot(
            alive_by=self.alive_by(),
            children_working=self.children.any_working(),
            seconds_since_child_progress=self.children.seconds_since_progress(),
        )


def test_a_child_that_keeps_writing_is_limited_by_the_session_ceiling(tmp_path: Path) -> None:
    session = _Session(tmp_path / "child")
    session.children.observe_line(_dispatch(session.transcript))

    assert session.stopped_after(child_writes_until=9000.0) == (
        int(_SESSION_CEILING),
        WatchdogFireReason.SESSION_CEILING_EXCEEDED,
    )


def test_without_a_session_ceiling_a_writing_child_is_charged_as_waiting(tmp_path: Path) -> None:
    session = _Session(tmp_path / "child", max_session=None)
    session.children.observe_line(_dispatch(session.transcript))

    assert session.stopped_after(child_writes_until=9000.0) == (
        int(_IDLE + _WAITING_CEILING),
        WatchdogFireReason.CHILDREN_PERSIST_TOO_LONG,
    )


def test_a_child_that_falls_silent_ends_at_the_waiting_ceiling(tmp_path: Path) -> None:
    session = _Session(tmp_path / "child")
    session.children.observe_line(_dispatch(session.transcript))

    stopped, reason = session.stopped_after(child_writes_until=200.0)

    assert reason is WatchdogFireReason.CHILDREN_PERSIST_TOO_LONG
    assert stopped == 200 + _PROGRESS_TTL + _WAITING_CEILING


def test_a_lead_that_alternates_output_and_waiting_still_ends(tmp_path: Path) -> None:
    session = _Session(tmp_path / "child")
    session.children.observe_line(_dispatch(session.transcript))

    stopped, reason = session.stopped_after(child_writes_until=0.0, lead_speaks_every=40)

    assert reason is WatchdogFireReason.CHILDREN_PERSIST_TOO_LONG
    assert stopped < _SESSION_CEILING


def test_the_leads_own_transcript_is_not_the_progress_of_a_child(tmp_path: Path) -> None:
    session = _Session(tmp_path / "lead")
    session.children.observe_line(_dispatch(session.transcript, conversation="lead"))

    stopped, reason = session.stopped_after(child_writes_until=9000.0, lead_speaks_every=40)

    assert reason is WatchdogFireReason.CHILDREN_PERSIST_TOO_LONG
    assert stopped < _SESSION_CEILING


def test_only_entries_written_after_the_dispatch_are_progress(tmp_path: Path) -> None:
    session = _Session(tmp_path / "child")
    session.write(_TOOL_CALL)
    session.children.observe_line(_dispatch(session.transcript))
    assert session.alive_by() is None

    session.write(_TOOL_CALL)
    assert session.alive_by() is AliveBy.FRESH_PROGRESS

    session.write(_FINAL_ANSWER)
    assert session.alive_by() is None


def test_a_transcript_that_was_never_dispatched_is_not_progress(tmp_path: Path) -> None:
    session = _Session(tmp_path / "another-run")
    session.write(_TOOL_CALL)

    assert session.alive_by() is None


def test_the_strategy_waits_for_a_child_that_writes(tmp_path: Path) -> None:
    transcript = tmp_path / "child"
    transcript.write_text(json.dumps(_TOOL_CALL) + "\n")
    registry = _registry(FakeClock().monotonic)
    strategy = strategy_for_transport(AgentTransport.AGY, registry=registry)
    strategy.observe_line(_dispatch(transcript))
    with transcript.open("a") as stream:
        stream.write(json.dumps(_TOOL_CALL) + "\n")

    state = strategy.classify_quiet(_NoProcess(), FakeLivenessProbe())

    assert state is AgentExecutionState.WAITING_ON_CHILD
    assert classify_child_snapshot(registry.snapshot("")).alive_by is AliveBy.FRESH_PROGRESS
