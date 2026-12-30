from __future__ import annotations

import io
import threading
from typing import TYPE_CHECKING

import pytest

from ralph.agents.execution_state import AgentExecutionState, GenericExecutionStrategy
from ralph.agents.idle_watchdog import TimeoutPolicy, WaitingStatusKind
from ralph.agents.invoke import IdleStreamTimeoutError, ProcessReaderCtx, read_lines_from_process
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport
from ralph.config.models import AgentConfig
from ralph.process.liveness import FakeLivenessProbe

if TYPE_CHECKING:
    from ralph.agents.execution_state import LiveDescendantHandle, LivenessProbe
    from ralph.agents.idle_watchdog import WaitingStatusEvent


class _LeadOfBusyChildren(GenericExecutionStrategy):
    def children_are_working(self) -> bool:
        return True

    def child_quiet_seconds(self) -> float | None:
        return 7.0

    def classify_quiet(
        self, handle: LiveDescendantHandle, liveness_probe: LivenessProbe
    ) -> AgentExecutionState:
        del handle, liveness_probe
        return AgentExecutionState.WAITING_ON_CHILD


class _SilentLead:
    def __init__(self) -> None:
        self.returncode: int | None = None
        self.stdout = self
        self.stderr = io.StringIO()
        self.pid = 999_998
        self._stopped = threading.Event()

    def __iter__(self) -> _SilentLead:
        return self

    def __next__(self) -> str:
        self._stopped.wait(5)
        raise StopIteration

    def terminate(self, grace_period_s: float | None = None, **_kwargs: object) -> None:
        del grace_period_s
        self.returncode = -15
        self._stopped.set()

    def wait(self, timeout: float | None = None) -> int | None:
        del timeout
        return self.returncode

    def poll(self) -> int | None:
        return self.returncode


def test_the_wait_shows_the_quiet_time_that_the_strategy_reports() -> None:
    events: list[WaitingStatusEvent] = []

    with pytest.raises(IdleStreamTimeoutError):
        list(
            read_lines_from_process(
                _SilentLead(),
                ctx=ProcessReaderCtx(
                    config=AgentConfig(cmd="agent", transport=AgentTransport.GENERIC),
                    policy=TimeoutPolicy(
                        idle_timeout_seconds=60.0,
                        idle_poll_interval_seconds=5.0,
                        max_session_seconds=300.0,
                    ),
                    execution_strategy=_LeadOfBusyChildren(),
                    liveness_probe=FakeLivenessProbe(active=False),
                    waiting_listener=events.append,
                ),
                _clock=FakeClock(start=0.0),
            )
        )

    entered = next(event for event in events if event.kind is WaitingStatusKind.ENTERED)
    assert entered.idle_elapsed_seconds >= 60.0
    assert entered.seconds_since_any_activity == 7.0
