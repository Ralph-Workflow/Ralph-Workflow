from __future__ import annotations

import io
import json
import os
import pty
import threading
import time
from contextlib import suppress
from dataclasses import dataclass, field

import psutil
import pytest

from ralph.agents.execution_state import strategy_for_transport
from ralph.agents.idle_watchdog import TimeoutPolicy
from ralph.agents.invoke import (
    AgentInactivityTimeoutError,
    AgentRunCtx,
    IdleStreamTimeoutError,
    InactivityTimeoutOpts,
    ProcessReaderCtx,
    PtyLineReader,
    read_lines_from_process,
)
from ralph.agents.timeout_clock import FakeClock
from ralph.checked_accessors import as_object_dict
from ralph.config.enums import AgentTransport
from ralph.config.models import AgentConfig
from ralph.process.liveness import FakeLivenessProbe
from ralph.timeout_defaults import EXEC_MAX_TIMEOUT_MS, IDLE_TIMEOUT_SECONDS

_LONGEST_COMMAND_SECONDS = EXEC_MAX_TIMEOUT_MS / 1000.0
_POLL_SECONDS = 5.0
_SLACK_SECONDS = 60.0


def _codex(event: str, **item: object) -> str:
    return json.dumps({"type": event, "item": {"id": "item_1", **item}})


def _agy(state: str) -> str:
    step = {
        "conversation_id": "lead",
        "step_index": 3,
        "state": state,
        "step_type": "tool",
        "tool_name": "run_command",
        "tool_info": {"name": "run_command", "parameters": {"CommandLine": "tsc -p ."}},
    }
    return json.dumps({"event": "step_update", "step_update": step})


def _claude(role: str, block: dict[str, object]) -> str:
    return json.dumps({"type": role, "message": {"role": role, "content": [block]}})


def _opencode(status: str) -> str:
    state = {
        "status": status,
        "input": {"command": "tsc -p ."},
        "output": "",
        "time": {"start": 1000, "end": 9000},
    }
    part = {"type": "tool", "tool": "bash", "callID": "call_1", "state": state}
    return json.dumps({"type": "tool_use", "sessionID": "ses_1", "part": part})


_STARTED = {
    "codex": (
        AgentTransport.CODEX,
        _codex(
            "item.started",
            type="command_execution",
            command="/usr/bin/zsh -lc tsc",
            status="in_progress",
        ),
    ),
    "codex exec": (
        AgentTransport.CODEX,
        _codex("item.started", type="tool_call", tool="exec", status="in_progress"),
    ),
    "agy": (AgentTransport.AGY, _agy("ACTIVE")),
    "claude": (
        AgentTransport.CLAUDE,
        _claude(
            "assistant",
            {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": "tsc"}},
        ),
    ),
    "pi": (
        AgentTransport.PI,
        json.dumps(
            {
                "type": "tool_execution_start",
                "toolCallId": "call_1",
                "toolName": "bash",
                "args": {"command": "tsc"},
            }
        ),
    ),
}

_FINISHED = {
    "codex": _codex(
        "item.completed", type="command_execution", command="tsc", status="completed", exit_code=0
    ),
    "codex exec": _codex("item.completed", type="tool_call", tool="exec", status="completed"),
    "agy": _agy("DONE"),
    "claude": _claude("user", {"type": "tool_result", "tool_use_id": "toolu_1", "content": "ok"}),
    "pi": json.dumps(
        {"type": "tool_execution_end", "toolCallId": "call_1", "toolName": "bash", "result": {}}
    ),
}


_AGENT_PID = 2**30


@dataclass(frozen=True)
class _CpuTimes:
    user: float
    system: float = 0.0


@dataclass
class _Process:
    pid: int
    cpu_seconds: float = 0.0
    kids: list[_Process] = field(default_factory=list)
    started_at: float = field(default_factory=lambda: time.time() - 600.0)

    def children(self, *, recursive: bool = False) -> list[_Process]:
        del recursive
        return self.kids

    def cpu_times(self) -> _CpuTimes:
        return _CpuTimes(self.cpu_seconds)

    def create_time(self) -> float:
        return self.started_at

    def parent(self) -> None:
        return None

    def is_running(self) -> bool:
        return True

    def status(self) -> str:
        return "sleeping"


def _agent_has_children(monkeypatch: pytest.MonkeyPatch, *cpu_seconds: float) -> None:
    kids = [_Process(_AGENT_PID + 1 + n, used) for n, used in enumerate(cpu_seconds)]
    agent = _Process(_AGENT_PID, kids=kids)
    monkeypatch.setattr(psutil, "Process", lambda pid: agent)


class _AgentThatFallsSilent:
    def __init__(self, lines: list[str], master_fd: int = -1, pid: int | None = None) -> None:
        self.pid = pid
        self.master_fd = master_fd
        self._lines = list(lines)
        self._stopped = threading.Event()
        self.returncode: int | None = None
        self.stdout = self
        self.stderr = io.StringIO()

    def __iter__(self) -> _AgentThatFallsSilent:
        return self

    def __next__(self) -> str:
        if self._lines:
            return self._lines.pop(0) + "\n"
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


_POLICY = TimeoutPolicy(
    idle_timeout_seconds=IDLE_TIMEOUT_SECONDS, idle_poll_interval_seconds=_POLL_SECONDS
)


def _stop(
    transport: AgentTransport, lines: list[str], *, pid: int | None = None
) -> tuple[float, IdleStreamTimeoutError]:
    clock = FakeClock()
    ctx = ProcessReaderCtx(
        config=AgentConfig(cmd=transport.value, transport=transport),
        policy=_POLICY,
        execution_strategy=strategy_for_transport(transport),
        liveness_probe=FakeLivenessProbe(active=False),
    )
    agent = _AgentThatFallsSilent(lines, pid=pid)
    with pytest.raises(IdleStreamTimeoutError) as stop:
        list(read_lines_from_process(agent, ctx=ctx, _clock=clock))
    return clock.monotonic(), stop.value


def _stopped_after(transport: AgentTransport, lines: list[str], *, pid: int | None = None) -> float:
    return _stop(transport, lines, pid=pid)[0]


def _stopped_after_through_a_terminal(transport: AgentTransport, lines: list[str]) -> float:
    master_fd, slave_fd = pty.openpty()
    clock = FakeClock()
    ctx = AgentRunCtx(
        config=AgentConfig(cmd=transport.value, transport=transport),
        show_progress=False,
        extra_env=None,
        workspace_path=None,
        policy=_POLICY,
        execution_strategy=strategy_for_transport(transport),
        liveness_probe=FakeLivenessProbe(active=False),
    )
    agent = _AgentThatFallsSilent([], master_fd)
    os.write(slave_fd, "".join(f"{line}\n" for line in lines).encode())
    try:
        with pytest.raises(IdleStreamTimeoutError):
            list(PtyLineReader(agent, transport.value, ctx, clock, None).read_lines())
    finally:
        for fd in (slave_fd, master_fd):
            with suppress(OSError):
                os.close(fd)
    return clock.monotonic()


@pytest.mark.parametrize("agent", list(_STARTED))
def test_a_quiet_agent_may_wait_for_its_own_command_as_long_as_a_command_may_run(
    agent: str,
) -> None:
    transport, started = _STARTED[agent]

    stopped = _stopped_after(transport, [started])

    longest_wait = IDLE_TIMEOUT_SECONDS + _LONGEST_COMMAND_SECONDS
    assert longest_wait - _POLL_SECONDS <= stopped <= longest_wait + _SLACK_SECONDS


@pytest.mark.parametrize("last_words", [[], ["The command ended, next I read the code."]])
@pytest.mark.parametrize("agent", list(_STARTED))
def test_an_agent_that_stays_silent_after_its_command_ended_gets_no_extra_time(
    agent: str, last_words: list[str]
) -> None:
    transport, started = _STARTED[agent]

    stopped = _stopped_after(transport, [started, _FINISHED[agent], *last_words])

    assert stopped <= IDLE_TIMEOUT_SECONDS + _SLACK_SECONDS


@pytest.mark.parametrize(
    ("transport", "line"),
    [
        (AgentTransport.OPENCODE, _opencode("completed")),
        (AgentTransport.OPENCODE, _opencode("error")),
        (AgentTransport.NANOCODER, "⚒ Executed execute_bash \u00d7 1"),
    ],
)
def test_an_agent_that_only_reports_finished_commands_gets_no_extra_time(
    transport: AgentTransport, line: str
) -> None:
    stopped = _stopped_after(transport, [line])

    assert stopped <= IDLE_TIMEOUT_SECONDS + _SLACK_SECONDS


def test_the_terminal_reader_treats_a_running_command_the_same_way() -> None:
    transport, started = _STARTED["agy"]

    waiting = _stopped_after_through_a_terminal(transport, [started])
    finished = _stopped_after_through_a_terminal(transport, [started, _FINISHED["agy"]])

    assert waiting >= IDLE_TIMEOUT_SECONDS + _LONGEST_COMMAND_SECONDS - _POLL_SECONDS
    assert finished <= IDLE_TIMEOUT_SECONDS + _SLACK_SECONDS


def test_several_running_commands_share_one_limit() -> None:
    transport, started = _STARTED["codex"]
    second = started.replace("item_1", "item_2")

    stopped = _stopped_after(transport, [started, second])

    assert stopped <= IDLE_TIMEOUT_SECONDS + _LONGEST_COMMAND_SECONDS + _SLACK_SECONDS


@pytest.mark.parametrize("agent", ["codex", "agy", "claude", "pi"])
def test_a_command_whose_process_is_gone_gets_no_extra_time(
    agent: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport, started = _STARTED[agent]
    _agent_has_children(monkeypatch)

    stopped = _stopped_after(transport, [started], pid=_AGENT_PID)

    assert stopped <= IDLE_TIMEOUT_SECONDS + _SLACK_SECONDS


def test_a_command_that_uses_no_cpu_keeps_its_time_while_the_agent_has_a_child(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport, started = _STARTED["codex"]
    _agent_has_children(monkeypatch, 0.0)

    stopped = _stopped_after(transport, [started], pid=_AGENT_PID)

    assert stopped >= IDLE_TIMEOUT_SECONDS + _LONGEST_COMMAND_SECONDS - _POLL_SECONDS


def test_the_stop_names_the_command_and_its_time_but_not_its_arguments() -> None:
    step = json.loads(_agy("ACTIVE"))
    parameters = {"CommandLine": "API_KEY=hunter2 bin/rails verify --token hunter3"}
    step["step_update"]["tool_info"]["parameters"] = parameters

    _, stop = _stop(AgentTransport.AGY, [json.dumps(step)])

    assert "its command `bin/rails` started 60" in str(stop)
    final = AgentInactivityTimeoutError(
        "agy",
        IDLE_TIMEOUT_SECONDS,
        opts=InactivityTimeoutOpts(reason=stop.reason, diagnostic=stop.diagnostic),
    )
    assert "its command `bin/rails` started 60" in str(final)
    assert "hunter" not in str(final)
    assert "hunter" not in str(stop)
    snapshot = (stop.diagnostic or {})["watchdog_snapshot"]
    assert "bin/rails" in str(snapshot)
    assert "hunter" not in str(snapshot)


_REPORTS_ONLY_THE_END = pytest.mark.parametrize(
    ("transport", "line"),
    [
        (AgentTransport.OPENCODE, _opencode("completed")),
        (AgentTransport.NANOCODER, "⚒ Executed execute_bash \u00d7 1"),
    ],
)


@_REPORTS_ONLY_THE_END
def test_a_command_that_uses_the_cpu_protects_an_agent_that_never_reports_its_start(
    transport: AgentTransport, line: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _agent_has_children(monkeypatch, 300.0)

    stopped = _stopped_after(transport, [line], pid=_AGENT_PID)

    assert stopped > IDLE_TIMEOUT_SECONDS + _LONGEST_COMMAND_SECONDS + _SLACK_SECONDS


def test_an_open_opencode_step_protects_a_command_that_uses_no_cpu(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _agent_has_children(monkeypatch, 0.0)
    step = json.dumps({"type": "step_start", "sessionID": "ses_1", "part": {"type": "step-start"}})

    stopped = _stopped_after(AgentTransport.OPENCODE, [step], pid=_AGENT_PID)

    assert stopped > IDLE_TIMEOUT_SECONDS + _LONGEST_COMMAND_SECONDS + _SLACK_SECONDS


def _name_in_the_stop(command: str) -> str:
    line = _codex("item.started", type="command_execution", command=command, status="in_progress")
    _, stop = _stop(AgentTransport.CODEX, [line])
    assert "hunter" not in str(stop)
    snapshot = as_object_dict((stop.diagnostic or {})["watchdog_snapshot"])
    return str(snapshot["open_command"])


@pytest.mark.parametrize(
    ("command", "named"),
    [
        ("/usr/bin/zsh -lc 'cargo test -p core'", "cargo"),
        ("/usr/bin/zsh -lc \"TOKEN='a hunter2 b' bin/rails verify\"", "bin/rails"),
        ("bash -c \"sh -c 'make verify'\"", "make"),
        ("/usr/bin/zsh script.sh", "/usr/bin/zsh"),
        ("TOKEN='abc hunter2 ghi' curl x", "curl"),
        ("TOKEN=a\\ hunter2 curl x", "curl"),
        ("TOKEN+=hunter2 curl x", "curl"),
        ("TOKEN=$(echo hunter2 hunter3) curl x", "bash"),
        ("TOKEN=`echo hunter2 hunter3` curl x", "bash"),
        ("TOKENS=(hunter1 hunter2) curl x", "bash"),
        ("TOKEN='abc hunter2 curl x", "bash"),
        ('/usr/bin/zsh -lc "TOKEN=\'abc hunter2 curl x"', "bash"),
        ("/usr/bin/zsh -lc", "bash"),
        ("TOKEN=hunter2", "bash"),
        ("/usr/bin/zsh -lc 'cat " + "x" * 20_000 + "'", "bash"),
    ],
)
def test_the_named_program_is_never_a_part_of_a_value(command: str, named: str) -> None:
    assert _name_in_the_stop(command) == named
