from __future__ import annotations

import fcntl
import json
import os
import shutil
from contextlib import nullcontext
from typing import TYPE_CHECKING

import pytest

from ralph.cli.commands.run import run_start_retention_sweep
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.protocol.startup import (
    READINESS_PROBE_MARK,
    initialize_request,
    initialized_notification,
    tools_list_request,
)
from ralph.mcp.server import append_wire_record, verify_chain
from ralph.mcp.server.runtime import JsonRpcRequest, McpServer, ServerState
from ralph.mcp.tools.bridge import build_ralph_tool_registry
from ralph.pipeline.one_run_per_folder import holds_the_run_lock_of, only_run_in
from ralph.workspace import agent_dir_retention
from ralph.workspace.agent_dir_retention import RetentionPassCoordinator, sweep_agent_dir
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from pathlib import Path

_SECRET = "s3cr3t"
_NOW = 1_000_000_000.0
_WEEK = 7 * 24 * 3600.0
_PROBE = (initialize_request, initialized_notification, tools_list_request)


def _ledgers(root: Path) -> list[Path]:
    return sorted((root / ".agent" / "tmp").glob("mcp-wire-ledger-*.jsonl"))


def _recorded(root: Path) -> list[object]:
    return [
        json.loads(line)["method"]
        for ledger in _ledgers(root)
        for line in ledger.read_text(encoding="utf-8").splitlines()
    ]


def _server(root: Path) -> McpServer:
    session = AgentSession("session", "run", "development", {"*"}, broker_secret=_SECRET)
    workspace = FsWorkspace(root)
    return McpServer(
        session=session,
        workspace=workspace,
        registry=build_ralph_tool_registry(session, workspace),
    )


def _send(server: McpServer, message: dict[str, object], **params: object) -> None:
    sent = message["params"]
    assert isinstance(sent, dict)
    request = JsonRpcRequest(
        jsonrpc="2.0",
        method=str(message["method"]),
        msg_id=message.get("id"),
        params={**sent, **params},
    )
    server.handle_request(request, ServerState.RUNNING)


def test_the_probe_is_not_recorded_but_a_clients_greeting_is(tmp_path: Path) -> None:
    server = _server(tmp_path)

    for message in _PROBE:
        _send(server, message())
    assert _recorded(tmp_path) == []

    for message in _PROBE:
        _send(server, message(), _meta={READINESS_PROBE_MARK: "yes"})
    assert _recorded(tmp_path) == ["initialize", "notifications/initialized", "tools/list"]


@pytest.mark.parametrize("method", ["tools/call", "resources/read", "notifications/reset_wrapup"])
def test_a_client_that_poses_as_the_probe_hides_nothing_else(tmp_path: Path, method: str) -> None:
    server = _server(tmp_path)
    _send(server, initialize_request())
    posing = {**tools_list_request(), "method": method}

    _send(server, posing, name="list_allowed_roots", arguments={}, uri="ralph://none")

    assert _recorded(tmp_path) == [method]


def _write(root: Path, secret: str, age_seconds: float) -> Path:
    before = set(_ledgers(root))
    append_wire_record(
        root, method="tools/call", tool_name="t", params={}, run_id="run", secret=secret
    )
    (ledger,) = set(_ledgers(root)) - before
    for path in (ledger, _lock_of(ledger)):
        os.utime(path, (_NOW - age_seconds, _NOW - age_seconds))
    return ledger


def _lock_of(ledger: Path) -> Path:
    return ledger.with_name(f"{ledger.name}.lock")


def _sweep(root: Path) -> None:
    sweep_agent_dir(root, keep_run_id=None, now=lambda: _NOW, only_run=holds_the_run_lock_of(root))


@pytest.fixture
def project(tmp_path: Path) -> Path:
    git = tmp_path / ".git"
    git.mkdir()
    (git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (git / "objects").mkdir()
    (git / "refs").mkdir()
    return tmp_path


def test_the_only_run_of_a_folder_removes_ledgers_unused_for_a_week(project: Path) -> None:
    old, fresh = _write(project, "old", _WEEK + 10), _write(project, "fresh", _WEEK - 10)

    with only_run_in(project, print) as free:
        assert free
        _sweep(project)

    assert not old.exists() and not _lock_of(old).exists()
    assert fresh.exists() and _lock_of(fresh).exists()


@pytest.mark.parametrize("holds_the_lock", [True, False])
def test_the_start_of_a_run_removes_them_only_with_the_run_lock(
    project: Path, monkeypatch: pytest.MonkeyPatch, holds_the_lock: bool
) -> None:
    monkeypatch.setattr(
        agent_dir_retention, "process_retention_coordinator", RetentionPassCoordinator
    )
    old = _write(project, "old", _WEEK)

    with only_run_in(project, print) if holds_the_lock else nullcontext():
        run_start_retention_sweep(
            project, keep_run_id=None, retention_max_age_seconds=None, emit_warning=pytest.fail
        )

    assert old.exists() is not holds_the_lock


def test_who_does_not_hold_the_run_lock_removes_no_ledger(project: Path) -> None:
    quiet = _write(project, "quiet", _WEEK + 10)
    elsewhere = project / "elsewhere"
    shutil.copytree(project / ".git", elsewhere / ".git")

    _sweep(project)
    with only_run_in(elsewhere, print) as free:
        assert free
        _sweep(project)

    assert quiet.exists() and _lock_of(quiet).exists()


def test_a_ledger_that_is_being_written_is_left_alone(project: Path) -> None:
    ledger = _write(project, "busy", _WEEK + 10)

    with _lock_of(ledger).open("a") as writer, only_run_in(project, print):
        fcntl.flock(writer.fileno(), fcntl.LOCK_EX)
        _sweep(project)

    assert ledger.exists() and _lock_of(ledger).exists()


def test_two_writers_never_hold_different_locks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = _lock_of(_write(tmp_path, _SECRET, 0))
    really_lock = fcntl.flock
    removed: list[bool] = []

    def removed_before_it_is_locked(descriptor: int, operation: int) -> None:
        if not removed:
            removed.append(True)
            lock.unlink()
        really_lock(descriptor, operation)
        if operation & fcntl.LOCK_EX:
            held = os.fstat(descriptor)
            in_place.append(lock.exists() and os.path.samestat(held, lock.stat()))

    in_place: list[bool] = []
    monkeypatch.setattr(fcntl, "flock", removed_before_it_is_locked)

    append_wire_record(
        tmp_path, method="tools/call", tool_name="t", params={}, run_id="run", secret=_SECRET
    )

    assert in_place == [False, True]
    assert _recorded(tmp_path) == ["tools/call", "tools/call"]
    assert verify_chain(tmp_path, _SECRET)
