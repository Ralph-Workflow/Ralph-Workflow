from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from contextlib import suppress
from typing import TYPE_CHECKING

import psutil
import pytest

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(60)]

_SERVER = """
import sys, threading, time
from ralph.mcp.server.runtime import (
    install_shutdown_signal_handlers,
    register_shutdown_hook,
    shutdown_hooks_on_exit,
)
from ralph.mcp.tools._exec_jobs import ExecJobRegistry

lock = threading.Lock()

def stop_with_the_lock():
    with lock:
        print("stopping", flush=True)
        time.sleep(0.5)
        print("stopped", flush=True)

register_shutdown_hook(stop_with_the_lock)
registry = ExecJobRegistry(auto_register_runtime_hooks=True)
install_shutdown_signal_handlers()
job = "import subprocess, sys; p = subprocess.Popen(['sleep', '60']); print(p.pid); p.wait()"
registry.start([sys.executable, "-c", job], capability="ProcessExecBounded")
with shutdown_hooks_on_exit():
    while True:
        with lock:
            print("ready", flush=True)
            time.sleep(float(sys.argv[1]))
        time.sleep(60)
"""
_STOPS_WITHIN_S = 10.0


def _stop(
    *signals: signal.Signals, holds_the_lock_for_s: float = 0.0, repeat_the_first: bool = False
) -> tuple[int, list[int]]:
    server = subprocess.Popen(
        [sys.executable, "-c", _SERVER, str(holds_the_lock_for_s)],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    started: list[psutil.Process] = []
    try:
        assert server.stdout is not None
        assert server.stdout.readline() == "ready\n"
        started = _job_tree(server.pid)
        first, *later = signals
        server.send_signal(first)
        if repeat_the_first:
            _send_until_it_ends(server, first)
        else:
            assert server.stdout.readline() == "stopping\n"
        for signum in later:
            server.send_signal(signum)
        returncode = server.wait(timeout=_STOPS_WITHIN_S)
        assert "stopped\n" in server.stdout.readlines()
        return returncode, _still_running(started)
    finally:
        server.kill()
        server.communicate()
        for process in started:
            with suppress(psutil.NoSuchProcess):
                process.kill()


def _send_until_it_ends(server: subprocess.Popen[str], signum: signal.Signals) -> None:
    deadline = time.monotonic() + _STOPS_WITHIN_S
    while server.poll() is None and time.monotonic() < deadline:
        server.send_signal(signum)
        time.sleep(0.005)


def _still_running(started: list[psutil.Process]) -> list[int]:
    deadline = time.monotonic() + 3.0
    while any(process.is_running() for process in started) and time.monotonic() < deadline:
        time.sleep(0.02)
    return [process.pid for process in started if process.is_running()]


def _job_tree(server_pid: int) -> list[psutil.Process]:
    server = psutil.Process(server_pid)
    for _ in range(200):
        tree = server.children(recursive=True)
        if any(process.name() == "sleep" for process in tree):
            return tree
        time.sleep(0.05)
    raise AssertionError("the job did not start")


@pytest.mark.parametrize(
    "signals",
    [
        (signal.SIGTERM, signal.SIGTERM),
        (signal.SIGTERM, signal.SIGINT),
        (signal.SIGHUP, signal.SIGTERM),
    ],
)
def test_a_second_signal_does_not_disturb_the_stop(signals: tuple[signal.Signals, ...]) -> None:
    assert _stop(*signals) == (128 + signals[0], [])


def test_one_signal_stops_a_server_that_holds_a_lock_its_stop_needs() -> None:
    assert _stop(signal.SIGTERM, holds_the_lock_for_s=60.0) == (128 + signal.SIGTERM, [])


def test_signals_that_go_on_until_the_end_do_not_cut_the_stop_short() -> None:
    assert _stop(signal.SIGTERM, repeat_the_first=True) == (128 + signal.SIGTERM, [])


def test_a_real_server_ends_at_once_when_every_signal_comes_twice(tmp_path: Path) -> None:
    server = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys; from ralph.mcp.server.runtime import main; main(sys.argv[1:])",
            "--workspace",
            str(tmp_path),
            "--port",
            "0",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        env={**os.environ, "HOME": str(tmp_path)},
    )
    try:
        assert server.stdout is not None
        assert "listening" in server.stdout.readline()
        server.send_signal(signal.SIGTERM)
        server.send_signal(signal.SIGTERM)
        assert server.wait(timeout=_STOPS_WITHIN_S) == 128 + signal.SIGTERM
    finally:
        server.kill()
        server.communicate()
