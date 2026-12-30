from __future__ import annotations

import os
import pty
import threading
from typing import TYPE_CHECKING

import pytest

from ralph.agents.idle_watchdog import TimeoutPolicy
from ralph.agents.invoke import AgentRunCtx, PtyLineReader, QuotaExhaustedError
from ralph.agents.timeout_clock import SystemClock
from ralph.config.enums import AgentTransport
from ralph.config.models import AgentConfig
from ralph.process.pty import wait_for_master_readable

if TYPE_CHECKING:
    from pathlib import Path

_PROVIDER_ERROR = '{"type":"error","error":{"message":"RESOURCE_EXHAUSTED (code 429)"}}\n'


class _AgentWhoseReaderIsStarvedOnceTerminated:
    pid: None = None
    returncode: int | None = None

    def __init__(self, master_fd: int) -> None:
        self.master_fd = master_fd
        self.reader_may_continue = threading.Event()
        self.starved: list[threading.Thread] = []
        self._terminated = False

    def poll(self) -> int | None:
        if self._terminated and threading.current_thread() is not threading.main_thread():
            self.starved.append(threading.current_thread())
            self.reader_may_continue.wait(5.0)
        return None

    def terminate(self, grace_period_s: float = 0.5, **kwargs: object) -> None:
        del grace_period_s, kwargs
        self._terminated = True


def test_an_interrupted_reader_does_not_consume_the_next_sessions_output(tmp_path: Path) -> None:
    first_master, first_slave = pty.openpty()
    next_master, next_slave = pty.openpty()
    ctx = AgentRunCtx(
        config=AgentConfig(cmd="claude", transport=AgentTransport.CLAUDE),
        show_progress=False,
        extra_env=None,
        workspace_path=tmp_path,
        policy=TimeoutPolicy(idle_timeout_seconds=300.0, process_monitor_enabled=False),
    )
    opened = [first_master, first_slave, next_master, next_slave]
    agent = _AgentWhoseReaderIsStarvedOnceTerminated(first_master)
    try:
        reader = PtyLineReader(agent, "claude", ctx, SystemClock(), extras=None)
        os.write(first_slave, _PROVIDER_ERROR.encode())
        with pytest.raises(QuotaExhaustedError):
            list(reader.read_lines())

        opened += [os.dup(next_master) for _ in range(6)]
        os.write(next_slave, b"output of the next session\n")
        agent.reader_may_continue.set()
        for thread in list(agent.starved):
            thread.join(0.2)

        assert wait_for_master_readable(next_master, 0.0)
    finally:
        agent.reader_may_continue.set()
        for fd in opened:
            os.close(fd)
