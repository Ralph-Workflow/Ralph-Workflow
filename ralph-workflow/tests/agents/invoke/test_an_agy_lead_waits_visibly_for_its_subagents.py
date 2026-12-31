from __future__ import annotations

import io
import json
import os
import pty
import threading
from contextlib import suppress
from typing import TYPE_CHECKING

import pytest

from ralph.agents.execution_state import strategy_for_transport
from ralph.agents.idle_watchdog import TimeoutPolicy, WaitingStatusKind
from ralph.agents.invoke import (
    AgentRunCtx,
    IdleStreamTimeoutError,
    ProcessReaderCtx,
    PtyLineReader,
    read_lines_from_process,
)
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport
from ralph.config.models import AgentConfig
from ralph.process.liveness import FakeLivenessProbe

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ralph.agents.execution_state import BaseExecutionStrategy
    from ralph.agents.idle_watchdog import WaitingStatusEvent

    type _Listener = Callable[[WaitingStatusEvent], None]
    type _Read = Callable[[BaseExecutionStrategy, _Listener], None]

_CONFIG = AgentConfig(cmd="agy", transport=AgentTransport.AGY)
_POLICY = TimeoutPolicy(
    idle_timeout_seconds=300.0, idle_poll_interval_seconds=5.0, max_session_seconds=300.0
)


def _step(step_type: str, state: str, **step: object) -> str:
    update = {"conversation_id": "lead", "step_type": step_type, "state": state, **step}
    return json.dumps({"event": "step_update", "step_update": update})


def _lead_with_a_working_subagent(transcript: Path) -> BaseExecutionStrategy:
    transcript.write_text(json.dumps({"type": "PLANNER_RESPONSE", "status": "RUNNING"}) + "\n")
    child = {"conversation_id": "child", "log_uri": transcript.as_uri()}
    strategy = strategy_for_transport(AgentTransport.AGY)
    strategy.observe_line(_step("subagent", "DONE", subagent_info={"subagents": [child]}))
    return strategy


class _SilentLead:
    pid = None

    def __init__(self, master_fd: int = -1) -> None:
        self.master_fd = master_fd
        self.returncode: int | None = None
        self.stdout = self
        self.stderr = io.StringIO()
        self._stopped = threading.Event()

    def __iter__(self) -> _SilentLead:
        return self

    def __next__(self) -> str:
        self._stopped.wait(5)
        raise StopIteration

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int | None:
        del timeout
        return self.returncode

    def terminate(self, grace_period_s: float = 0.5, **_kwargs: object) -> None:
        del grace_period_s
        self.returncode = -15
        self._stopped.set()

    def record_terminal_reason(self, reason: str) -> None:
        del reason


def _read_through_a_pipe(strategy: BaseExecutionStrategy, listener: _Listener) -> None:
    ctx = ProcessReaderCtx(
        config=_CONFIG,
        policy=_POLICY,
        execution_strategy=strategy,
        liveness_probe=FakeLivenessProbe(active=False),
        waiting_listener=listener,
    )
    list(read_lines_from_process(_SilentLead(), ctx=ctx, _clock=FakeClock()))


def _read_through_a_terminal(strategy: BaseExecutionStrategy, listener: _Listener) -> None:
    master_fd, slave_fd = pty.openpty()
    ctx = AgentRunCtx(
        config=_CONFIG,
        show_progress=False,
        extra_env=None,
        workspace_path=None,
        policy=_POLICY,
        execution_strategy=strategy,
        liveness_probe=FakeLivenessProbe(active=False),
        waiting_listener=listener,
    )
    try:
        list(PtyLineReader(_SilentLead(master_fd), "agy", ctx, FakeClock(), None).read_lines())
    finally:
        for fd in (slave_fd, master_fd):
            with suppress(OSError):
                os.close(fd)


_READERS = pytest.mark.parametrize("read", [_read_through_a_pipe, _read_through_a_terminal])


def _entered(read: _Read, strategy: BaseExecutionStrategy) -> list[WaitingStatusEvent]:
    events: list[WaitingStatusEvent] = []
    with pytest.raises(IdleStreamTimeoutError):
        read(strategy, events.append)
    return [event for event in events if event.kind is WaitingStatusKind.ENTERED]


@_READERS
@pytest.mark.parametrize("last_step", ["subagent", "agent_response", "system_message", "tool"])
def test_a_silent_agy_lead_is_shown_as_waiting_after_one_report_interval(
    tmp_path: Path, read: _Read, last_step: str
) -> None:
    strategy = _lead_with_a_working_subagent(tmp_path / "transcript.jsonl")
    strategy.observe_line(_step(last_step, "DONE"))

    [entered] = _entered(read, strategy)

    assert entered.waited_seconds == pytest.approx(30.0, abs=5.0)
    assert entered.diagnostic["working_child_count"] == 1


@_READERS
def test_an_agy_lead_that_runs_a_tool_itself_is_not_shown_as_waiting(
    tmp_path: Path, read: _Read
) -> None:
    strategy = _lead_with_a_working_subagent(tmp_path / "transcript.jsonl")
    strategy.observe_line(_step("tool", "ACTIVE", tool_name="run_command"))

    assert _entered(read, strategy) == []


@pytest.mark.parametrize("transport", [t for t in AgentTransport if t is not AgentTransport.AGY])
def test_no_other_agent_claims_to_know_whether_its_lead_runs_a_tool(
    transport: AgentTransport,
) -> None:
    strategy = strategy_for_transport(transport)
    strategy.observe_line(_step("tool", "DONE"))

    assert strategy.lead_call_is_open() is None
