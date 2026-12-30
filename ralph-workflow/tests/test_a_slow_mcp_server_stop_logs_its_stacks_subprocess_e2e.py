from __future__ import annotations

import os
import signal
import subprocess
import sys

import pytest

from ralph.mcp.server import SHUTDOWN_TERMINATE_GRACE_S
from ralph.mcp.server.runtime import SHUTDOWN_STACK_DUMP_DELAY_S

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(30)]

_SECRET = "value-of-a-credential"
_SERVER = """
import os, sys, threading, time
from ralph.mcp.server.runtime import install_shutdown_signal_handlers

def tool_that_does_not_return(credential, seconds):
    time.sleep(seconds)

install_shutdown_signal_handlers(stack_dump_delay_s=float(sys.argv[2]))
worker = threading.Thread(
    target=tool_that_does_not_return, args=(os.environ["TOOL_SECRET"], float(sys.argv[1]))
)
worker.start()
print("ready", flush=True)
while True:
    time.sleep(0.05)
"""


def _stopped_server(*, blocked_for_s: float, dump_after_s: float) -> tuple[int, str]:
    server = subprocess.Popen(
        [sys.executable, "-c", _SERVER, str(blocked_for_s), str(dump_after_s)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "TOOL_SECRET": _SECRET},
    )
    try:
        assert server.stdout is not None
        assert server.stdout.readline() == "ready\n"
        server.send_signal(signal.SIGTERM)
        _, logged = server.communicate(timeout=20)
    finally:
        server.kill()
        server.wait()
    return server.returncode, logged


def test_a_stop_that_hangs_logs_every_stack_once_without_values() -> None:
    returncode, logged = _stopped_server(blocked_for_s=3.0, dump_after_s=0.3)

    assert returncode == 128 + signal.SIGTERM
    assert "tool_that_does_not_return" in logged
    assert "_shutdown" in logged
    assert logged.count("Timeout (") == 1
    assert _SECRET not in logged


def test_a_normal_stop_logs_nothing() -> None:
    assert _stopped_server(blocked_for_s=0.0, dump_after_s=15.0) == (128 + signal.SIGTERM, "")


def test_the_stacks_are_logged_before_the_server_is_killed() -> None:
    assert 1.0 <= SHUTDOWN_STACK_DUMP_DELAY_S <= SHUTDOWN_TERMINATE_GRACE_S - 1.0
