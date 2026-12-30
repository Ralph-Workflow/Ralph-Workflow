from __future__ import annotations

import json
import threading
from typing import TYPE_CHECKING

import pytest

from ralph.agents.execution_state import OpenCodeExecutionStrategy
from ralph.agents.idle_watchdog import TimeoutPolicy
from ralph.agents.invoke import (
    CompletionCheckOptions,
    IdleStreamTimeoutError,
    ProcessReaderCtx,
    QuotaExhaustedError,
    check_process_result,
    read_lines_from_process,
)
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport
from ralph.config.models import AgentConfig

if TYPE_CHECKING:
    from collections.abc import Iterator

_PER_MINUTE = (
    '429 {"type":"error","error":{"type":"rate_limit_error",'
    '"message":"rate limit exceeded(TPM) (1039)"},"request_id":"0784"}'
)
_PLAN_USED_UP = "429 The Token Plan usage limit has been reached. (2067)"


def _event(kind: str, **fields: object) -> str:
    return json.dumps({"type": kind, **fields})


def _refused(detail: str = _PER_MINUTE) -> str:
    return _event(
        "message_end",
        message={
            "role": "assistant",
            "content": [],
            "stopReason": "error",
            "errorMessage": detail,
        },
    )


def _answered(stop_reason: str = "toolUse") -> str:
    return _event(
        "message_end",
        message={
            "role": "assistant",
            "content": [{"type": "text", "text": "Carrying on."}],
            "stopReason": stop_reason,
        },
    )


def _retrying(attempt: int) -> str:
    return _event(
        "auto_retry_start",
        attempt=attempt,
        maxAttempts=3,
        delayMs=2000,
        errorMessage=_PER_MINUTE,
    )


_RECOVERED = _event("auto_retry_end", success=True, attempt=1)
_GAVE_UP = _event("auto_retry_end", success=False, attempt=3, finalError=_PER_MINUTE)
_SETTLED = _event("agent_settled", aborted=False)


class _Pipe:
    def __init__(self, lines: list[str]) -> None:
        self._lines = lines
        self.consumed = threading.Event()
        self.closed = threading.Event()

    def __iter__(self) -> Iterator[str]:
        yield from self._lines
        self.consumed.set()
        self.closed.wait(5)


class _Handle:
    stdin = None
    stderr = None
    pid: int | None = None

    def __init__(self, stdout: list[str]) -> None:
        self.stdout = _Pipe([line + "\n" for line in stdout])
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int | None:
        del timeout
        return self.returncode

    def terminate(self, grace_period_s: float | None = None, **_kwargs: object) -> None:
        del grace_period_s
        self.returncode = -15
        self.stdout.consumed.set()
        self.stdout.closed.set()


class _ClockThatStartsOnceOutputIsRead(FakeClock):
    def __init__(self, handle: _Handle) -> None:
        super().__init__(start=0.0)
        self.handle = handle

    def wait_for_event(self, event: threading.Event, seconds: float) -> bool:
        assert self.handle.stdout.consumed.wait(5)
        return super().wait_for_event(event, seconds)


def _read_pi_until_stopped(*stdout: str) -> tuple[Exception, float]:
    handle = _Handle(list(stdout))
    clock = _ClockThatStartsOnceOutputIsRead(handle)
    with pytest.raises((QuotaExhaustedError, IdleStreamTimeoutError)) as stopped:
        list(
            read_lines_from_process(
                handle,
                ctx=ProcessReaderCtx(
                    config=AgentConfig(cmd="pi", transport=AgentTransport.PI),
                    policy=TimeoutPolicy(
                        idle_timeout_seconds=300.0,
                        drain_window_seconds=0.0,
                        idle_poll_interval_seconds=1.0,
                        process_monitor_enabled=False,
                    ),
                    execution_strategy=OpenCodeExecutionStrategy(),
                ),
                _clock=clock,
            )
        )
    return stopped.value, clock.monotonic()


@pytest.mark.parametrize("recovery", [[_answered(), _RECOVERED], [_answered()], [_RECOVERED]])
def test_pi_keeps_running_when_its_retry_gets_through(recovery: list[str]) -> None:
    stopped, elapsed = _read_pi_until_stopped(_refused(), _retrying(1), *recovery)

    assert isinstance(stopped, IdleStreamTimeoutError)
    assert elapsed >= 300.0


def test_pi_is_stopped_as_soon_as_it_gives_up_retrying() -> None:
    stopped, elapsed = _read_pi_until_stopped(
        _refused(), _retrying(1), _refused(), _retrying(2), _refused(), _GAVE_UP
    )

    assert isinstance(stopped, QuotaExhaustedError)
    assert "TPM" in stopped.provider_quota_detail
    assert elapsed < 5.0


def test_a_limit_pi_does_not_retry_still_stops_it_at_once() -> None:
    stopped, elapsed = _read_pi_until_stopped(_refused(_PLAN_USED_UP), _SETTLED)

    assert isinstance(stopped, QuotaExhaustedError)
    assert elapsed < 5.0


def test_a_refused_pi_that_goes_silent_is_not_waited_on_forever() -> None:
    stopped, elapsed = _read_pi_until_stopped(_refused(), _retrying(1))

    assert isinstance(stopped, QuotaExhaustedError)
    assert 90.0 <= elapsed < 120.0


def test_a_later_limit_is_judged_afresh_after_a_recovery() -> None:
    stopped, _elapsed = _read_pi_until_stopped(
        _refused(), _retrying(1), _answered(), _RECOVERED, _refused(_PLAN_USED_UP), _SETTLED
    )

    assert isinstance(stopped, QuotaExhaustedError)
    assert "2067" in stopped.provider_quota_detail


class _ExitedCleanly:
    stderr = None
    pid: int | None = None
    returncode = 0

    def poll(self) -> int:
        return 0

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        return 0


def _finish(*output: str) -> None:
    check_process_result(
        _ExitedCleanly(),
        "pi",
        parsed_output=list(output),
        check_options=CompletionCheckOptions(requires_completion_evidence=False),
    )


def test_a_finished_session_is_not_blamed_for_a_refusal_it_recovered_from() -> None:
    _finish(_refused(), _retrying(1), _answered(), _RECOVERED, _answered("stop"), _SETTLED)


def test_a_session_that_ended_on_the_refusal_is_still_blamed() -> None:
    with pytest.raises(QuotaExhaustedError):
        _finish(_answered(), _refused(), _GAVE_UP, _SETTLED)
