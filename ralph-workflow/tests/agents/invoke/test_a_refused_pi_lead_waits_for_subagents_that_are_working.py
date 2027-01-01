from __future__ import annotations

import json
import threading
from typing import TYPE_CHECKING

import pytest

from ralph.agents.execution_state import OpenCodeExecutionStrategy
from ralph.agents.idle_watchdog import TimeoutPolicy
from ralph.agents.invoke import (
    IdleStreamTimeoutError,
    ProcessReaderCtx,
    QuotaExhaustedError,
    read_lines_from_process,
)
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport
from ralph.config.models import AgentConfig

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_LEAD = "01a2c875-cc28-73b4-901d-d68bd9b11d0a"
_RATE_LIMITED = (
    '429: {"code":"model_cooldown","message":"All credentials for model zai/glm-5.3-flash are '
    'cooling down (last error: [1302][Rate limit reached for requests])","reset_seconds":1}'
)
_IDLE_TIMEOUT = 300.0


def _message(role: str, stop_reason: str | None = None, error: str | None = None) -> str:
    message: dict[str, object] = {"role": role, "content": []}
    if stop_reason is not None:
        message["stopReason"] = stop_reason
    if error is not None:
        message["errorMessage"] = error
    return json.dumps({"type": "message", "message": message})


_REFUSED = _message("assistant", "error", _RATE_LIMITED)
_ANSWERED = _message("assistant", "toolUse")
_WAITS_TO_ASK_AGAIN = json.dumps(
    {
        "type": "message",
        "message": {
            "role": "assistant",
            "content": [],
            "stopReason": "stop",
            "errorMessage": _RATE_LIMITED,
            "ralphAsksAgainInMs": 2_000,
        },
    }
)
_TOOL_RESULT = _message("toolResult")
_FINISHED = _message("assistant", "stop")
_NOTE = json.dumps({"type": "context_edit"})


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


def _subagent(sessions_dir: Path, name: str, *entries: str) -> None:
    run = sessions_dir / "--project--" / f"2026-12-30T19-38-12-905Z_{_LEAD}" / name / "run-0"
    run.mkdir(parents=True)
    (run / "session.jsonl").write_text("\n".join(entries) + "\n", encoding="utf-8")


def _lead_is_refused_then_goes_quiet(sessions_dir: Path) -> tuple[Exception, float]:
    project = sessions_dir / "--project--"
    project.mkdir(parents=True, exist_ok=True)
    (project / f"2026-12-30T19-38-12-905Z_{_LEAD}.jsonl").write_text("", encoding="utf-8")
    refusal = {"role": "assistant", "content": [], "stopReason": "error"}
    handle = _Handle(
        [
            json.dumps({"type": "session", "version": 3, "id": _LEAD}),
            json.dumps(
                {"type": "message_end", "message": {**refusal, "errorMessage": _RATE_LIMITED}}
            ),
        ]
    )
    clock = _ClockThatStartsOnceOutputIsRead(handle)
    with pytest.raises((QuotaExhaustedError, IdleStreamTimeoutError)) as stopped:
        list(
            read_lines_from_process(
                handle,
                ctx=ProcessReaderCtx(
                    config=AgentConfig(cmd="pi", transport=AgentTransport.PI),
                    policy=TimeoutPolicy(
                        idle_timeout_seconds=_IDLE_TIMEOUT,
                        drain_window_seconds=0.0,
                        idle_poll_interval_seconds=1.0,
                        process_monitor_enabled=False,
                    ),
                    execution_strategy=OpenCodeExecutionStrategy(),
                    pi_sessions_dir=sessions_dir,
                ),
                _clock=clock,
            )
        )
    return stopped.value, clock.monotonic()


@pytest.mark.parametrize(
    "entries",
    [
        [_REFUSED, _NOTE, _ANSWERED],
        [_REFUSED, _ANSWERED, _TOOL_RESULT],
        [_ANSWERED, _WAITS_TO_ASK_AGAIN],
        [_ANSWERED, _TOOL_RESULT, _NOTE],
    ],
)
def test_a_refused_lead_is_kept_while_a_subagent_is_getting_answers(
    tmp_path: Path, entries: list[str]
) -> None:
    _subagent(tmp_path, "refused", _REFUSED)
    _subagent(tmp_path, "working", *entries)

    stopped, elapsed = _lead_is_refused_then_goes_quiet(tmp_path)

    assert isinstance(stopped, IdleStreamTimeoutError)
    assert elapsed >= _IDLE_TIMEOUT


@pytest.mark.parametrize("entries", [[_REFUSED, _NOTE], [_ANSWERED, _FINISHED]])
def test_a_refused_lead_is_stopped_when_no_subagent_is_still_working(
    tmp_path: Path, entries: list[str]
) -> None:
    _subagent(tmp_path, "one", *entries)

    stopped, elapsed = _lead_is_refused_then_goes_quiet(tmp_path)

    assert isinstance(stopped, QuotaExhaustedError)
    assert elapsed < 120.0


def test_a_subagent_of_another_session_does_not_keep_a_refused_lead(tmp_path: Path) -> None:
    other = tmp_path / "--project--" / "2026-12-30T18-00-00-000Z_other" / "working" / "run-0"
    other.mkdir(parents=True)
    (other / "session.jsonl").write_text(_ANSWERED + "\n", encoding="utf-8")

    stopped, _elapsed = _lead_is_refused_then_goes_quiet(tmp_path)

    assert isinstance(stopped, QuotaExhaustedError)
