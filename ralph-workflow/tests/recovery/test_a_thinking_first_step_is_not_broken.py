from __future__ import annotations

import json

import pytest

from ralph.agents.execution_state import AgentExecutionState, OpenCodeExecutionStrategy
from ralph.agents.idle_watchdog import (
    AliveBy,
    CorroborationSnapshot,
    IdleWatchdog,
    TimeoutPolicy,
    WatchdogVerdict,
)
from ralph.agents.invoke import BrokenAgentExitError, check_broken_agent_timer
from ralph.agents.timeout_clock import FakeClock
from ralph.process.manager import ManagedProcess
from ralph.timeout_defaults import (
    IDLE_TIMEOUT_SECONDS,
    MAX_WAITING_ON_CHILD_NO_PROGRESS_SECONDS,
    NO_OUTPUT_AT_START_SECONDS,
)

_BROKEN_AFTER = NO_OUTPUT_AT_START_SECONDS - 3.0
_SILENCE_LIMIT = IDLE_TIMEOUT_SECONDS + (MAX_WAITING_ON_CHILD_NO_PROGRESS_SECONDS or 0.0)


class _LiveHandle(ManagedProcess):
    def __init__(self) -> None:
        self.terminated = False

    @property
    def pid(self) -> int:
        return 0

    def poll(self) -> int | None:
        return None

    def terminate(self, grace_period_s: float | None = None, **_kwargs: object) -> None:
        del grace_period_s
        self.terminated = True


class _Run:
    def __init__(self) -> None:
        self.clock = FakeClock(start=0.0)
        self.strategy = OpenCodeExecutionStrategy()
        self.handle = _LiveHandle()
        self.watchdog = IdleWatchdog(
            TimeoutPolicy(idle_timeout_seconds=IDLE_TIMEOUT_SECONDS),
            self.clock,
            corroborator=lambda: CorroborationSnapshot(alive_by=AliveBy.LOG_STALE_WHILE_ALIVE),
        )
        self.watchdog.record_invocation_start()

    def step(self, kind: str) -> None:
        self.strategy.observe_line(json.dumps({"type": kind, "part": {"messageID": "msg_1"}}))
        self.watchdog.record_lifecycle_activity()

    def check(self) -> None:
        check_broken_agent_timer(
            self.handle, self.watchdog, "opencode", execution_strategy=self.strategy
        )


def test_a_step_that_only_thinks_is_not_called_broken() -> None:
    run = _Run()
    run.clock.advance(5.0)
    run.step("step_start")
    run.clock.advance(_SILENCE_LIMIT - 1.0)
    run.check()
    assert run.handle.terminated is False


def test_a_thinking_step_still_ends_at_the_silence_limit() -> None:
    run = _Run()
    run.step("step_start")

    def quiet() -> AgentExecutionState:
        return AgentExecutionState.WAITING_ON_CHILD

    while run.watchdog.evaluate(classify_quiet=quiet) is not WatchdogVerdict.FIRE:
        assert run.clock.monotonic() < _SILENCE_LIMIT + 5.0
        run.clock.advance(5.0)
        run.check()
    assert run.clock.monotonic() >= _SILENCE_LIMIT


def test_a_provider_that_never_answers_is_still_found_at_the_same_second() -> None:
    run = _Run()
    run.clock.advance(_BROKEN_AFTER - 1.0)
    run.check()
    run.clock.advance(1.0)
    with pytest.raises(BrokenAgentExitError, match="check credentials or provider") as broken:
        run.check()
    assert broken.value.reason == "no_output"
    assert run.handle.terminated is True


def test_an_empty_answer_is_still_broken_but_does_not_blame_the_credentials() -> None:
    run = _Run()
    run.step("step_start")
    run.step("step_finish")
    run.clock.advance(_BROKEN_AFTER)
    with pytest.raises(BrokenAgentExitError, match="the provider answered") as broken:
        run.check()
    assert broken.value.reason == "no_llm_activity"
    assert "credentials" not in str(broken.value)
