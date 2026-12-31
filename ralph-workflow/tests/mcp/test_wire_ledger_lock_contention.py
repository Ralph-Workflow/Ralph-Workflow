from __future__ import annotations

import fcntl
import signal
import threading
from contextlib import contextmanager
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.server._json_rpc_request import JsonRpcRequest
from ralph.mcp.server._mcp_server import McpServer
from ralph.mcp.server._server_state import ServerState
from ralph.mcp.server._wire_ledger import (
    append_wire_record,
    finish_late_records,
    verify_chain,
    wire_evidence_for,
)
from ralph.mcp.server.runtime import install_shutdown_signal_handlers, shutdown_hooks_on_exit
from ralph.mcp.tools.bridge._registry import build_ralph_tool_registry
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    import loguru

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_contended_lock_drops_the_frame_without_raising_or_breaking_the_chain": (
        "a record that met a busy lock was lost; it is now written when the lock is free, so the "
        "replacement asserts every record arrives, on an intact chain, with a warning for each"
    ),
    "test_a_server_that_is_told_to_stop_writes_the_waiting_records": (
        "the signal handler ran the shutdown hooks itself and could wait for a lock of the thread "
        "it interrupted; the hooks now run when the main thread leaves shutdown_hooks_on_exit"
    ),
}

_SECRET = "contention-secret"
_FAST_DEADLINE_S = 0.05
_FRAMES_KEPT = 3


def _append(root: Path) -> object:
    return append_wire_record(
        root,
        method="tools/call",
        tool_name="t",
        params={},
        run_id="run-1",
        secret=_SECRET,
        lock_timeout_s=_FAST_DEADLINE_S,
    )


def _ledger_row_count(root: Path) -> int:
    ledger = next((root / ".agent" / "tmp").glob("mcp-wire-ledger-*.jsonl"))
    return len(ledger.read_text(encoding="utf-8").splitlines())


def _wait_for_late_records() -> None:
    for thread in threading.enumerate():
        if thread.name == "wire-ledger-late":
            thread.join(timeout=0.8)


@contextmanager
def _held_lock(root: Path) -> Iterator[None]:
    lock_file = next((root / ".agent" / "tmp").glob("mcp-wire-ledger-*.jsonl.lock"))
    with lock_file.open("w", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def test_a_record_that_meets_a_held_lock_is_written_once_the_lock_is_free(
    tmp_path: Path,
) -> None:
    assert _append(tmp_path) is not None
    warnings: list[str] = []
    sink_id = logger.add(lambda message: warnings.append(str(message)), level="WARNING")
    try:
        with _held_lock(tmp_path):
            assert _append(tmp_path) is None
            assert _append(tmp_path) is None
    finally:
        logger.remove(sink_id)
    _wait_for_late_records()
    assert _append(tmp_path) is not None

    assert _ledger_row_count(tmp_path) == _FRAMES_KEPT + 1
    assert verify_chain(tmp_path, _SECRET) is True
    assert wire_evidence_for(tmp_path, "run-1", tool_name="t", secret=_SECRET) is True
    assert sum("tools/call t" in warning for warning in warnings) == _FRAMES_KEPT - 1


def _session() -> AgentSession:
    return AgentSession(
        session_id="session-1",
        run_id="run-1",
        drain="development",
        capabilities={"WorkspaceRead", "RunReportProgress"},
        broker_secret=_SECRET,
    )


def _server(root: Path) -> McpServer:
    session = _session()
    workspace = FsWorkspace(root)
    return McpServer(session, workspace, build_ralph_tool_registry(session, workspace))


def test_tools_call_succeeds_while_the_ledger_lock_is_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("ralph.mcp.server._wire_ledger.DEFAULT_LOCK_TIMEOUT_S", _FAST_DEADLINE_S)
    (tmp_path / "a.txt").write_text("hello", encoding="utf-8")
    server = _server(tmp_path)
    state = ServerState.RUNNING
    server.handle_request(JsonRpcRequest(jsonrpc="2.0", method="tools/list", msg_id=1), state)

    with _held_lock(tmp_path):
        response, _ = server.handle_request(
            JsonRpcRequest(
                jsonrpc="2.0",
                method="tools/call",
                msg_id=2,
                params={"name": "read_file", "arguments": {"path": "a.txt"}},
            ),
            state,
        )
    _wait_for_late_records()

    assert response is not None
    assert response.error is None


def test_a_failed_ledger_append_logs_without_a_traceback(tmp_path: Path) -> None:
    (tmp_path / ".agent").mkdir()
    (tmp_path / ".agent" / "tmp").write_text("not a directory", encoding="utf-8")
    server = _server(tmp_path)
    carried_traceback: list[bool] = []

    def _sink(message: loguru.Message) -> None:
        rec = message.record
        carried_traceback.append(rec["exception"] is not None)

    sink_id = logger.add(_sink, level="DEBUG")
    try:
        server.handle_request(
            JsonRpcRequest(jsonrpc="2.0", method="notifications/initialized", msg_id=None),
            ServerState.RUNNING,
        )
    finally:
        logger.remove(sink_id)

    assert carried_traceback
    assert not any(carried_traceback)


def _append_as(root: Path, tool_name: str) -> object:
    return append_wire_record(
        root,
        method="tools/call",
        tool_name=tool_name,
        params={"k": "v"},
        run_id="run-1",
        secret=_SECRET,
        lock_timeout_s=0.0,
    )


@contextmanager
def _captured_warnings() -> Iterator[list[str]]:
    warnings: list[str] = []
    sink_id = logger.add(lambda message: warnings.append(str(message)), level="WARNING")
    try:
        yield warnings
    finally:
        logger.remove(sink_id)


def test_a_writer_thread_that_cannot_start_neither_fails_the_call_nor_blocks_later_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _append(tmp_path) is not None

    def refuse(_thread: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    with _captured_warnings() as warnings, _held_lock(tmp_path):
        with monkeypatch.context() as patch:
            patch.setattr(threading.Thread, "start", refuse)
            assert _append_as(tmp_path, "first") is None
        assert _append_as(tmp_path, "second") is None
    _wait_for_late_records()

    for tool_name in ("first", "second"):
        assert wire_evidence_for(tmp_path, "run-1", tool_name=tool_name, secret=_SECRET)
    assert any("can't start new thread" in warning for warning in warnings)


def test_a_late_record_that_cannot_be_encoded_does_not_stop_the_next_one(tmp_path: Path) -> None:
    assert _append(tmp_path) is not None
    with _captured_warnings() as warnings:
        with _held_lock(tmp_path):
            assert _append_as(tmp_path, "bad\ud800") is None
            assert _append_as(tmp_path, "good") is None
        _wait_for_late_records()

    assert wire_evidence_for(tmp_path, "run-1", tool_name="good", secret=_SECRET)
    assert any("is not recorded: UnicodeEncodeError" in warning for warning in warnings)


def test_a_server_that_is_told_to_stop_writes_the_waiting_records(tmp_path: Path) -> None:
    assert _append(tmp_path) is not None
    stop_signals = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
    previous = {signum: signal.getsignal(signum) for signum in stop_signals}
    install_shutdown_signal_handlers()
    try:
        with _captured_warnings() as warnings:
            with _held_lock(tmp_path):
                assert _append_as(tmp_path, "waiting") is None
            with pytest.raises(SystemExit), shutdown_hooks_on_exit():
                signal.raise_signal(signal.SIGTERM)
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)

    assert wire_evidence_for(tmp_path, "run-1", tool_name="waiting", secret=_SECRET)
    assert not any("lost" in warning for warning in warnings)


def test_a_normal_exit_says_once_how_many_records_it_lost(tmp_path: Path) -> None:
    assert _append(tmp_path) is not None
    with _captured_warnings() as warnings, _held_lock(tmp_path):
        assert _append_as(tmp_path, "one") is None
        assert _append_as(tmp_path, "two") is None
        finish_late_records(timeout_s=0.02)
        finish_late_records(timeout_s=0.02)
    _wait_for_late_records()

    assert sum("2 late records are lost" in warning for warning in warnings) == 1
