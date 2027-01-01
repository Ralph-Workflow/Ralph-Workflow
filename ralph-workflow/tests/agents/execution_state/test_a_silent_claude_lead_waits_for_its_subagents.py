from __future__ import annotations

import json

import pytest

from ralph.agents.execution_state import (
    ClaudeExecutionStrategy,
    ClaudeInteractiveExecutionStrategy,
)
from ralph.agents.idle_watchdog import (
    CorroborationSnapshot,
    IdleWatchdog,
    TimeoutPolicy,
    WatchdogVerdict,
)
from ralph.agents.timeout_clock import FakeClock
from ralph.process.liveness import FakeLivenessProbe
from ralph.timeout_defaults import IDLE_TIMEOUT_SECONDS

_TICK_SECONDS = 5.0
_FIFTEEN_MINUTES = 900.0
_SLACK_SECONDS = 60.0


class _NoDescendants:
    def has_live_descendants(self) -> bool:
        return False


class _SilentLead:
    def __init__(self, strategy_type: type[ClaudeExecutionStrategy]) -> None:
        self.clock = FakeClock(start=1000.0)
        self.strategy = strategy_type(clock=self.clock.monotonic)
        self.watchdog = IdleWatchdog(
            TimeoutPolicy(
                idle_timeout_seconds=IDLE_TIMEOUT_SECONDS,
                idle_poll_interval_seconds=_TICK_SECONDS,
            ),
            self.clock,
            corroborator=lambda: CorroborationSnapshot(
                scoped_child_active=False,
                children_working=self.strategy.children_are_working(),
                seconds_since_child_progress=self.strategy.seconds_since_child_progress(),
            ),
        )
        self.watchdog.record_invocation_start()
        self.watchdog.record_tool_use_activity()

    def _subagent_writes(self) -> None:
        self.watchdog.record_subagent_work(description="tool: Read")
        self.strategy.record_native_child_progress("claude-transcripts")

    def stopped_after(self, *, writes_every: float, writes_until: float) -> float | None:
        start = written_at = self.clock.monotonic()
        while (silent := self.clock.monotonic() - start) < _FIFTEEN_MINUTES:
            if silent <= writes_until and self.clock.monotonic() - written_at >= writes_every:
                written_at = self.clock.monotonic()
                self._subagent_writes()
            self.clock.advance(_TICK_SECONDS)
            verdict = self.watchdog.evaluate(
                classify_quiet=lambda: self.strategy.classify_quiet(
                    _NoDescendants(), FakeLivenessProbe(active=False)
                )
            )
            if verdict is WatchdogVerdict.FIRE:
                return self.clock.monotonic() - start
        return None


@pytest.fixture(params=[False, True], ids=["call open", "after a tool result"])
def lead(request: pytest.FixtureRequest) -> _SilentLead:
    lead = _SilentLead(ClaudeInteractiveExecutionStrategy)
    if request.param:
        lead.watchdog.record_tool_result_activity()
    return lead


@pytest.mark.parametrize("writes_every", [20.0, 40.0, 120.0, 250.0])
def test_a_silent_lead_waits_while_its_subagents_write(
    lead: _SilentLead, writes_every: float
) -> None:
    assert lead.stopped_after(writes_every=writes_every, writes_until=_FIFTEEN_MINUTES) is None


def test_a_silent_lead_without_subagents_is_stopped_as_before(lead: _SilentLead) -> None:
    stopped = lead.stopped_after(writes_every=_FIFTEEN_MINUTES, writes_until=0.0)

    assert stopped is not None
    assert stopped <= IDLE_TIMEOUT_SECONDS + _SLACK_SECONDS


def test_a_silent_lead_is_stopped_once_its_subagents_have_gone_quiet(lead: _SilentLead) -> None:
    stopped = lead.stopped_after(writes_every=100.0, writes_until=300.0)

    assert stopped is not None
    assert IDLE_TIMEOUT_SECONDS + 250.0 <= stopped <= 300.0 + IDLE_TIMEOUT_SECONDS + _SLACK_SECONDS


def test_a_subagent_that_reported_its_end_no_longer_counts() -> None:
    clock = FakeClock(start=1000.0)
    strategy = ClaudeExecutionStrategy(clock=clock.monotonic)
    strategy.observe_line(
        json.dumps({"type": "assistant", "parent_tool_use_id": "toolu_1", "message": {}})
    )
    clock.advance(40.0)
    assert strategy.seconds_since_child_progress() == pytest.approx(40.0)

    result = {"type": "tool_result", "tool_use_id": "toolu_1", "content": "done"}
    strategy.observe_line(json.dumps({"type": "user", "message": {"content": [result]}}))

    assert strategy.seconds_since_child_progress() is None


def test_the_subagent_that_wrote_last_decides() -> None:
    clock = FakeClock(start=1000.0)
    strategy = ClaudeExecutionStrategy(clock=clock.monotonic)
    for child, pause in (("toolu_quiet", 250.0), ("toolu_busy", 100.0)):
        strategy.observe_line(
            json.dumps({"type": "assistant", "parent_tool_use_id": child, "message": {}})
        )
        clock.advance(pause)

    assert strategy.seconds_since_child_progress() == pytest.approx(100.0)
