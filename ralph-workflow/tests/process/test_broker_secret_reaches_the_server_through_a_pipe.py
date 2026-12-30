from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, TypeGuard

import pytest

from ralph.agents.invoke import parent_broker_secret
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.server import lifecycle
from ralph.mcp.server.lifecycle import (
    McpRestartPolicy,
    McpServerError,
    McpServerExtras,
    start_mcp_server,
)
from ralph.process.manager import SpawnOptions, default_sync_process_factory
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from datetime import timedelta

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(30)]

_NAME = "RALPH_BROKER_SECRET"
_FD_NAME = "RALPH_BROKER_SECRET_FD"
_DUMMY = "dummy-value-for-this-test"
_RECEIVER = """
import os, subprocess, sys
from ralph.agents._broker_secret import parent_broker_secret
from ralph.agents._broker_secret_pipe import receive_broker_secret
named = os.environ.get("RALPH_BROKER_SECRET_FD")
print("RALPH_BROKER_SECRET" in os.environ, named is not None)
receive_broker_secret()
print(parent_broker_secret())
print("RALPH_BROKER_SECRET_FD" in os.environ)
probe = "import os, sys\\ntry:\\n os.fstat(int(sys.argv[1]))\\n print('open')\\n" \
    "except OSError:\\n print('closed')"
subprocess.run([sys.executable, "-c", probe, named], close_fds=False, check=True)
"""


class _Popen(Protocol):
    def __call__(self, command: list[str], *, env: dict[str, str], **kwargs: object) -> object: ...


def _starts_programs(value: object) -> TypeGuard[_Popen]:
    return callable(value)


def _env(**extra: str) -> dict[str, str]:
    clean = {key: value for key, value in os.environ.items() if key not in {_NAME, _FD_NAME}}
    return {**clean, "PYTHONPATH": str(Path(__file__).parents[2]), "PYTHONUNBUFFERED": "1", **extra}


def _session(tmp_path: Path) -> tuple[AgentSession, FsWorkspace]:
    session = AgentSession(
        session_id="session-pipe",
        run_id="run-pipe",
        drain="development",
        capabilities={"WorkspaceRead"},
    )
    return session, FsWorkspace(tmp_path)


@pytest.mark.parametrize("on_a_thread", [False, True])
def test_a_child_reads_the_secret_once_and_passes_nothing_on(on_a_thread: bool) -> None:
    outputs: list[str] = []

    def spawn() -> None:
        process = default_sync_process_factory(
            [sys.executable, "-c", _RECEIVER],
            SpawnOptions(
                env=_env(**{_NAME: _DUMMY}),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                allow_broker_secret=True,
            ),
        )
        raw, _ = process.communicate(timeout=20)
        outputs.append(os.fsdecode(raw or b""))

    if on_a_thread:
        worker = threading.Thread(target=spawn)
        worker.start()
        worker.join()
    else:
        spawn()

    assert outputs[0].splitlines() == ["False True", _DUMMY, "False", "closed"]


@pytest.mark.parametrize("crashed", [False, True])
def test_no_start_shows_the_secret_and_a_replacement_still_holds_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, crashed: bool
) -> None:
    monkeypatch.setenv(_NAME, _DUMMY)
    shown: list[bool] = []
    popen: object = subprocess.Popen
    assert _starts_programs(popen)

    def observed(command: list[str], *, env: dict[str, str], **kwargs: object) -> object:
        if "ralph.mcp.server" in command:
            shown.append(any(_DUMMY in text for text in (*command, *env.values())))
        return popen(command, env=env, **kwargs)

    def unreachable(_endpoint: str, _timeout: timedelta) -> None:
        raise ConnectionResetError

    monkeypatch.setattr(subprocess, "Popen", observed)
    if not crashed:
        monkeypatch.setattr("ralph.mcp.server.lifecycle.probe_mcp_http_endpoint", unreachable)
    policy = McpRestartPolicy(max_restarts=3, cooldown_seconds=0.0)
    bridge = start_mcp_server(*_session(tmp_path), extras=McpServerExtras(restart_policy=policy))
    try:
        first = bridge.process.pid
        if crashed:
            os.kill(first, signal.SIGKILL)
        deadline = time.monotonic() + 15
        while bridge.process.pid == first and time.monotonic() < deadline:
            bridge.check_health_and_restart_if_needed()
        replaced = bridge.process.pid != first
    finally:
        bridge.shutdown()

    assert replaced
    assert shown == [False, False]


@pytest.mark.parametrize("fault", ["not-a-number", "closed", "empty", "writer still open"])
def test_a_server_without_its_secret_stops_with_a_clear_message(fault: str, tmp_path: Path) -> None:
    read_fd, write_fd = os.pipe()
    if fault == "empty":
        os.close(write_fd)
    try:
        finished = subprocess.run(
            [sys.executable, "-P", "-m", "ralph.mcp.server", "--workspace", str(tmp_path)],
            env=_env(**{_FD_NAME: "x" if fault == "not-a-number" else str(read_fd)}),
            pass_fds=() if fault == "closed" else (read_fd,),
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    finally:
        os.close(read_fd)
        if fault != "empty":
            os.close(write_fd)

    assert finished.returncode != 0
    assert "did not receive its broker secret" in finished.stderr


def test_a_secret_that_does_not_fit_is_refused_without_blocking() -> None:
    with pytest.raises(OSError, match="broker secret is too long") as refused:
        default_sync_process_factory(
            [sys.executable, "-c", ""],
            SpawnOptions(env=_env(**{_NAME: _DUMMY * 4_000}), allow_broker_secret=True),
        )

    assert _DUMMY not in str(refused.value)


def test_a_server_of_an_older_generation_is_refused_with_a_clear_message(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(_NAME, _DUMMY)
    older = tmp_path / "older"

    def resolve(*, executable: Path, package_root: Path) -> tuple[Path, Path]:
        assert package_root != older
        return executable, older

    monkeypatch.setattr(lifecycle, "resolve_mcp_runtime", resolve)

    with pytest.raises(McpServerError, match="older than this run") as refused:
        start_mcp_server(*_session(tmp_path))

    assert _DUMMY not in str(refused.value)
    assert parent_broker_secret() == _DUMMY
