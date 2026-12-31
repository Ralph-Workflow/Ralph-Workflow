from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path

import pytest
from typing_extensions import get_protocol_members

from ralph.mcp.protocol.session import AgentSession, McpSession
from ralph.mcp.server.runtime_session import FileBackedSession

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_mcp_session_protocol_has_expected_member_count": (
        "the session gained refused_completions, which ends repeated refused declarations, "
        "shown_hints, which keeps exec from repeating its usage hints, and "
        "reviewed_binary_size_limit, the limit of the commit review that declare_complete names early"
    ),
    "test_file_backed_session_returns_sensible_values_for_all_properties": (
        "reviewed_binary_size_limit is None in a session whose work no commit review measures, "
        "as required_artifact_type is None where the phase requires no artifact"
    ),
}


def _make_file_backed_session(tmp_path: Path) -> FileBackedSession:
    session_file = tmp_path / "session.json"
    session_file.write_text(
        json.dumps(
            {
                "session_id": "sess-prop-b",
                "run_id": "run-prop-b",
                "drain": "standalone",
                "capabilities": ["ProcessExecBounded", "WorkspaceRead"],
                "created_at": 12345.0,
            }
        ),
        encoding="utf-8",
    )
    return FileBackedSession(session_file)


def _make_agent_session() -> AgentSession:
    return AgentSession(
        session_id="agent-prop-b",
        run_id="run-agent-prop-b",
        drain="standalone",
        capabilities={"ProcessExecBounded", "WorkspaceRead"},
        created_at=12345.0,
    )


def _all_mcp_session_members() -> list[str]:
    return sorted(get_protocol_members(McpSession))


def test_mcp_session_protocol_has_expected_member_count() -> None:
    members = _all_mcp_session_members()
    assert len(members) == 35, (
        f"McpSession expected to declare 35 members, found {len(members)}: {members}"
    )


def test_every_mcp_session_member_is_callable_on_file_backed_session(
    tmp_path: Path,
) -> None:
    session = _make_file_backed_session(tmp_path)
    missing: list[str] = []
    for name in _all_mcp_session_members():
        try:
            _ = getattr(session, name)
        except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
            missing.append(f"{name}: {type(exc).__name__}: {exc}")
    assert not missing, f"FileBackedSession unreachable members: {missing}"


def test_every_mcp_session_member_is_callable_on_agent_session() -> None:
    session = _make_agent_session()
    for name in _all_mcp_session_members():
        _ = getattr(session, name)


def test_file_backed_session_returns_sensible_values_for_all_properties(
    tmp_path: Path,
) -> None:
    session = _make_file_backed_session(tmp_path)
    nullable = {
        "tool_output_sink_entry",
        "edit_area_result",
        "worker_artifact_dir",
        "worker_namespace",
        "policy_flags",
        "stored_capability_profile",
        "broker_secret",
        "explore_index",
        "exec_resource_resolver",
        "delegated_agent_id",
        "delegated_model_identity",
        "delegated_capability_profile",
        "codex_client_version",
        "required_artifact_type",
        "reviewed_binary_size_limit",
    }
    for name in _all_mcp_session_members():
        if name in nullable:
            continue
        value = getattr(session, name)
        assert value is not None, f"{name} returned None"


def test_file_backed_session_supports_sink_swap_contract(tmp_path: Path) -> None:
    session = _make_file_backed_session(tmp_path)
    events: list[dict[str, object]] = []
    session.tool_output_sink_entry = (threading.get_ident(), events.append)
    sink = session.current_thread_tool_output_sink()
    assert sink is not None
    sink({"event": "ok"})
    assert events == [{"event": "ok"}]
    session.tool_output_sink_entry = None
    assert session.current_thread_tool_output_sink() is None


def test_check_capability_returns_approved_for_granted_capability(tmp_path: Path) -> None:
    session = _make_file_backed_session(tmp_path)
    result = session.check_capability("ProcessExecBounded")
    assert result == "approved"


def test_check_capability_returns_denied_for_ungranted_capability(tmp_path: Path) -> None:
    session = _make_file_backed_session(tmp_path)
    result = session.check_capability("WorkspaceWriteEphemeral")
    assert result == "denied"


def test_is_parallel_worker_returns_bool(tmp_path: Path) -> None:
    session = _make_file_backed_session(tmp_path)
    assert isinstance(session.is_parallel_worker(), bool)


def test_check_edit_area_returns_approved_for_non_parallel(tmp_path: Path) -> None:
    session = _make_file_backed_session(tmp_path)
    assert session.check_edit_area("some/path.py") == "approved"


def test_both_session_types_satisfy_mcp_session_protocol(tmp_path: Path) -> None:
    file_backed: McpSession = _make_file_backed_session(tmp_path)
    in_memory: McpSession = _make_agent_session()
    assert file_backed.session_id == "sess-prop-b"
    assert in_memory.session_id == "agent-prop-b"


@pytest.mark.timeout_seconds(5)
def test_no_isinstance_narrowing_on_session_in_mcp_package(tmp_path: Path) -> None:
    mcp_pkg = Path(__file__).parent.parent / "ralph" / "mcp"
    needle = b"isinstance(session, FileBackedSession"
    hits: list[str] = []
    for py_file in mcp_pkg.rglob("*.py"):
        if needle in py_file.read_bytes():
            rel = py_file.relative_to(Path(__file__).parent.parent)
            hits.append(f"{rel}")
    assert not hits, f"isinstance narrowing of session to FileBackedSession: {hits}"


@pytest.mark.timeout_seconds(10)
def test_no_cast_of_mcp_session_anywhere(tmp_path: Path) -> None:
    ralph_root = Path(__file__).parent.parent / "ralph"
    base_path = Path(__file__).parent.parent
    needle1 = b"cast"
    needle2 = b"McpSession"
    pattern = re.compile(rb"cast\s*\(\s*['\"]McpSession['\"]")
    hits: list[str] = []
    for dirpath, _, filenames in os.walk(ralph_root):
        for fname in filenames:
            if not fname.endswith(".py"):
                continue
            try:
                content = Path(dirpath, fname).read_bytes()
            except OSError:
                continue
            if needle1 in content and needle2 in content and pattern.search(content):
                hits.append(str(Path(dirpath, fname).relative_to(base_path)))
    assert not hits, f"Found ... laundering: {hits}"


def test_runtime_session_returns_typed_mcp_session(tmp_path: Path) -> None:
    text = (
        Path(__file__).parent.parent / "ralph" / "mcp" / "server" / "runtime_session.py"
    ).read_text()
    assert "McpSession" in text, "runtime_session.py missing typed return"
    assert "from ralph.mcp.protocol.session import" in text


@pytest.mark.parametrize("name", _all_mcp_session_members())
def test_each_mcp_session_member_is_reachable_on_file_backed(name: str, tmp_path: Path) -> None:
    session = _make_file_backed_session(tmp_path)
    assert hasattr(session, name), f"FileBackedSession missing {name!r}"


@pytest.mark.parametrize("name", _all_mcp_session_members())
def test_each_mcp_session_member_is_reachable_on_agent_session(name: str) -> None:
    session = _make_agent_session()
    assert hasattr(session, name), f"AgentSession missing {name!r}"
