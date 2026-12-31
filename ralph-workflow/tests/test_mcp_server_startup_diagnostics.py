from __future__ import annotations

import socket
import threading
from collections.abc import Iterator
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.protocol.env import MCP_SESSION_FILE_ENV
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.protocol.startup import PreflightError, preflight_http_mcp_server_tools
from ralph.mcp.server import lifecycle
from ralph.mcp.server.lifecycle import (
    McpServerError,
    ProcessLike,
    SpawnProcess,
    mcp_server_log_path,
)
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from pathlib import Path

_CHILD_DIAGNOSTIC = "UpstreamValidationError: custom MCP server 'docs-mcp' is unreachable"
_PREFLIGHT_BUDGET = timedelta(seconds=5)


_created_sockets: list[socket.socket] = []


class _LiveProcess:
    def __init__(self) -> None:
        self.pid = 4321

    def poll(self) -> int | None:
        return None

    def terminate(self, grace_period_s: float = 5.0, **_kwargs: object) -> None:
        del grace_period_s

    def wait(self, timeout: float | None = None) -> int | None:
        del timeout
        return 0

    def kill(self, **_kwargs: object) -> None:
        return None


def _deps(tmp_path: Path, spawn: SpawnProcess) -> lifecycle.LifecycleDeps:
    def fake_create_session_file(root: Path, session: object) -> Path:
        del root, session
        path = tmp_path / "session.json"
        path.write_text("{}", encoding="utf-8")
        return path

    def fake_preflight(
        endpoint: str, required_tools: list[str], timeout: timedelta, stop: object
    ) -> None:
        del required_tools, timeout
        raise PreflightError(f"failed to connect to MCP endpoint {endpoint}: [Errno 61] refused")

    def fake_reserve_listening_socket() -> tuple[str, int, socket.socket]:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        _created_sockets.append(sock)
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        addr: tuple[str, int] = sock.getsockname()[:2]
        return addr[0], addr[1], sock

    return lifecycle.LifecycleDeps(
        reserve_listening_socket=fake_reserve_listening_socket,
        create_session_file=fake_create_session_file,
        subprocess_env=lambda session_file: {str(MCP_SESSION_FILE_ENV): str(session_file)},
        spawn_process=spawn,
        preflight=fake_preflight,
        preflight_timeout=lambda: _PREFLIGHT_BUDGET,
    )


@pytest.fixture(autouse=True)
def _close_created_sockets() -> Iterator[None]:
    yield
    for sock in _created_sockets:
        sock.close()
    _created_sockets.clear()


def _session() -> AgentSession:
    return AgentSession(
        session_id="session-startup-diagnostics",
        run_id="run-startup-diagnostics",
        drain="development",
        capabilities={"WorkspaceRead"},
    )


def test_startup_failure_reports_the_child_diagnostic_output(tmp_path: Path) -> None:
    def spawn(
        command: list[str],
        cwd: Path,
        env: dict[str, str],
        *,
        phase: str | None = None,
        pass_fds: tuple[int, ...] = (),
    ) -> ProcessLike:
        del command, env, phase
        log = mcp_server_log_path(cwd)
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(
            f"Traceback (most recent call last):\n{_CHILD_DIAGNOSTIC}\n", encoding="utf-8"
        )
        return _LiveProcess()

    with pytest.raises(McpServerError) as excinfo:
        lifecycle.start_mcp_server(_session(), FsWorkspace(tmp_path), deps=_deps(tmp_path, spawn))

    assert _CHILD_DIAGNOSTIC in str(excinfo.value)


def test_startup_failure_omits_output_written_before_this_spawn(tmp_path: Path) -> None:
    stale = "UpstreamValidationError: custom MCP server 'previous-run' is unreachable"
    log = mcp_server_log_path(tmp_path)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(f"{stale}\n", encoding="utf-8")

    def spawn(
        command: list[str],
        cwd: Path,
        env: dict[str, str],
        *,
        phase: str | None = None,
        pass_fds: tuple[int, ...] = (),
    ) -> ProcessLike:
        del command, env, phase
        with mcp_server_log_path(cwd).open("a", encoding="utf-8") as stream:
            stream.write(f"{_CHILD_DIAGNOSTIC}\n")
        return _LiveProcess()

    with pytest.raises(McpServerError) as excinfo:
        lifecycle.start_mcp_server(_session(), FsWorkspace(tmp_path), deps=_deps(tmp_path, spawn))

    message = str(excinfo.value)
    assert _CHILD_DIAGNOSTIC in message
    assert stale not in message


def test_startup_failure_without_child_output_still_reports_the_endpoint(tmp_path: Path) -> None:
    def spawn(
        command: list[str],
        cwd: Path,
        env: dict[str, str],
        *,
        phase: str | None = None,
        pass_fds: tuple[int, ...] = (),
    ) -> ProcessLike:
        del command, cwd, env, phase
        return _LiveProcess()

    with pytest.raises(McpServerError) as excinfo:
        lifecycle.start_mcp_server(_session(), FsWorkspace(tmp_path), deps=_deps(tmp_path, spawn))

    assert "did not become ready" in str(excinfo.value)


class _ExitedProcess(_LiveProcess):
    def poll(self) -> int | None:
        return 1


class _InterruptedProcess(_LiveProcess):
    def __init__(self) -> None:
        super().__init__()
        self._interrupted = False

    def poll(self) -> int | None:
        if not self._interrupted:
            self._interrupted = True
            raise KeyboardInterrupt
        return 1


@pytest.mark.parametrize(
    ("process", "failure"),
    [(_ExitedProcess, McpServerError), (_InterruptedProcess, KeyboardInterrupt)],
)
def test_a_failed_start_leaves_no_preflight_behind(
    tmp_path: Path, process: type[_LiveProcess], failure: type[BaseException]
) -> None:
    def spawn(
        command: list[str],
        cwd: Path,
        env: dict[str, str],
        *,
        phase: str | None = None,
        pass_fds: tuple[int, ...] = (),
    ) -> ProcessLike:
        del command, cwd, env, phase, pass_fds
        return process()

    deps = _deps(tmp_path, spawn).__replace__(preflight=preflight_http_mcp_server_tools)
    before = threading.enumerate()

    with pytest.raises(failure):
        lifecycle.start_mcp_server(_session(), FsWorkspace(tmp_path), deps=deps)

    left_behind = [thread for thread in threading.enumerate() if thread not in before]
    for thread in left_behind:
        thread.join(timeout=_PREFLIGHT_BUDGET.total_seconds() / 2)
    assert [thread.name for thread in left_behind if thread.is_alive()] == []
