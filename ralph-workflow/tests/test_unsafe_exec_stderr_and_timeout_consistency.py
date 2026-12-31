from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING

import pytest

import ralph.mcp.tools._exec_completed_process as exec_completed_process
from ralph.agents.parsers import CodexParser
from ralph.display.activity_model import ActivityProvider
from ralph.display.agent_event_renderer import (
    normalize_event_from_agent_output_line,
    render_event,
)
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.tools.coordination import ToolContent, ToolResult
from ralph.mcp.tools.exec import (
    PROCESS_EXEC_BOUNDED_CAPABILITY,
    ExecRunDeps,
    handle_exec_command,
    parse_exec_params,
)
from ralph.mcp.tools.unsafe_exec import (
    PROCESS_EXEC_UNBOUNDED_CAPABILITY,
    handle_unsafe_exec,
)
from ralph.timeout_defaults import EXEC_DEFAULT_TIMEOUT_MS, EXEC_MAX_TIMEOUT_MS
from tests.mock_session import MockSession
from tests.mock_workspace_root import MockWorkspaceRoot

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_the_git_tools_are_recommended_only_for_what_they_can_do": (
        "the advice led to calls for two commands at once, which no git tool can run; it now "
        "needs a command that one git tool can do as a whole"
    ),
}


def _result_runner(*, stdout: bytes = b"", stderr: bytes = b"", returncode: int = 0) -> ExecRunDeps:
    def run(
        _argv: list[str], _cwd: Path, _timeout: float | None
    ) -> exec_completed_process._CompletedProcessAdapter:
        return exec_completed_process._CompletedProcessAdapter(
            stdout=stdout, stderr=stderr, returncode=returncode
        )

    return ExecRunDeps(runner=run)


def _timeout_runner() -> ExecRunDeps:
    def run(
        _argv: list[str], _cwd: Path, timeout: float | None
    ) -> exec_completed_process._CompletedProcessAdapter:
        raise subprocess.TimeoutExpired(
            cmd="slow", timeout=timeout or 1.0, output=b"progress-line", stderr=b"warning-line"
        )

    return ExecRunDeps(runner=run)


def test_zero_exit_with_stderr_is_success_for_exec_and_unsafe_exec(tmp_path: Path) -> None:
    workspace = MockWorkspaceRoot(tmp_path)
    exec_result = handle_exec_command(
        MockSession({PROCESS_EXEC_BOUNDED_CAPABILITY}),
        workspace,
        {"command": "echo"},
        deps=_result_runner(stderr=b"warning"),
    )
    unsafe_result = handle_unsafe_exec(
        MockSession({PROCESS_EXEC_UNBOUNDED_CAPABILITY}),
        workspace,
        {"command": "echo okay"},
        deps=_result_runner(stderr=b"warning"),
    )

    assert exec_result.is_error is False
    assert unsafe_result.is_error is False


def test_nonzero_exit_without_stderr_is_error_for_exec_and_unsafe_exec(tmp_path: Path) -> None:
    workspace = MockWorkspaceRoot(tmp_path)
    exec_result = handle_exec_command(
        MockSession({PROCESS_EXEC_BOUNDED_CAPABILITY}),
        workspace,
        {"command": "false"},
        deps=_result_runner(returncode=1),
    )
    unsafe_result = handle_unsafe_exec(
        MockSession({PROCESS_EXEC_UNBOUNDED_CAPABILITY}),
        workspace,
        {"command": "false"},
        deps=_result_runner(returncode=1),
    )

    assert exec_result.is_error is True
    assert unsafe_result.is_error is True


def test_timeout_is_error_with_guidance_and_partial_output_for_exec_family(tmp_path: Path) -> None:
    workspace = MockWorkspaceRoot(tmp_path)
    exec_result = handle_exec_command(
        MockSession({PROCESS_EXEC_BOUNDED_CAPABILITY}),
        workspace,
        {"command": "slow", "timeout_ms": 5000},
        deps=_timeout_runner(),
    )
    unsafe_result = handle_unsafe_exec(
        MockSession({PROCESS_EXEC_UNBOUNDED_CAPABILITY}),
        workspace,
        {"command": "slow", "timeout_ms": 5000},
        deps=_timeout_runner(),
    )

    for result in (exec_result, unsafe_result):
        assert result.is_error is True
        content = result.content[0]
        assert isinstance(content, ToolContent)
        assert "progress-line" in content.text
        assert "warning-line" in content.text
        assert "10000" in content.text


def test_exec_timeout_parsing_clamps_invalid_and_oversized_values() -> None:
    assert (
        parse_exec_params({"command": "echo", "timeout_ms": 0}).timeout_ms
        == EXEC_DEFAULT_TIMEOUT_MS
    )
    assert (
        parse_exec_params({"command": "echo", "timeout_ms": -1}).timeout_ms
        == EXEC_DEFAULT_TIMEOUT_MS
    )
    assert (
        parse_exec_params({"command": "echo", "timeout_ms": "bad"}).timeout_ms
        == EXEC_DEFAULT_TIMEOUT_MS
    )
    assert (
        parse_exec_params({"command": "echo", "timeout_ms": EXEC_MAX_TIMEOUT_MS + 1}).timeout_ms
        == EXEC_MAX_TIMEOUT_MS
    )


def test_unsafe_exec_regression_timeout_parsing_clamps_invalid_and_oversized_values(
    tmp_path: Path,
) -> None:
    forwarded_timeouts: list[float | None] = []

    def run(
        _argv: list[str], _cwd: Path, timeout: float | None
    ) -> exec_completed_process._CompletedProcessAdapter:
        forwarded_timeouts.append(timeout)
        return exec_completed_process._CompletedProcessAdapter(stdout=b"", stderr=b"", returncode=0)

    session = MockSession({PROCESS_EXEC_UNBOUNDED_CAPABILITY})
    workspace = MockWorkspaceRoot(tmp_path)
    cases = (
        (0, EXEC_DEFAULT_TIMEOUT_MS),
        (-1, EXEC_DEFAULT_TIMEOUT_MS),
        ("bad", EXEC_DEFAULT_TIMEOUT_MS),
        (EXEC_MAX_TIMEOUT_MS + 1, EXEC_MAX_TIMEOUT_MS),
    )

    for timeout_ms, expected_timeout_ms in cases:
        result = handle_unsafe_exec(
            session,
            workspace,
            {"command": "echo okay", "timeout_ms": timeout_ms},
            deps=ExecRunDeps(runner=run),
        )

        assert result.is_error is False
        assert forwarded_timeouts[-1] == expected_timeout_ms / 1000


def _run(
    handler: Callable[..., ToolResult],
    root: Path,
    command: object,
    *,
    code: int = 1,
    stdout: str = "",
    stderr: str = "",
    session: AgentSession | None = None,
) -> tuple[bool, str]:
    result = handler(
        session or MockSession({"ProcessExecBounded", "ProcessExecUnbounded"}),
        MockWorkspaceRoot(root),
        {"command": command},
        _result_runner(stdout=stdout.encode(), stderr=stderr.encode(), returncode=code),
    )
    block = result.content[0]
    assert isinstance(block, ToolContent)
    return result.is_error, block.text


_HANDLERS = pytest.mark.parametrize("handler", [handle_exec_command, handle_unsafe_exec])


@_HANDLERS
@pytest.mark.parametrize(
    "command",
    [
        "grep -n needle notes.txt",
        "/usr/bin/egrep needle notes.txt",
        "rg needle src 2>/dev/null",
        "git grep -n -E 'a|b' -- file",
        "git -C sub --no-pager grep needle",
        "LC_ALL=C grep needle notes.txt",
    ],
)
def test_a_single_search_that_ends_with_1_found_nothing(
    handler: Callable[..., ToolResult], tmp_path: Path, command: str
) -> None:
    is_error, text = _run(handler, tmp_path, command)

    assert not is_error
    assert "Exit code: 1 (no match)\n" in text


@_HANDLERS
@pytest.mark.parametrize(
    ("command", "code", "stderr"),
    [
        ("grep needle notes.txt", 2, ""),
        ("grep needle notes.txt", 1, "grep: notes.txt: Permission denied"),
        ("git grep needle", 128, "fatal: not a git repository"),
        ("git diff --exit-code", 1, ""),
        ("test -f notes.txt", 1, ""),
        ("grep needle notes.txt | wc -l", 1, ""),
        ("cat notes.txt | grep needle", 1, ""),
        ("make && grep needle notes.txt", 1, ""),
        ("grep needle notes.txt\nfalse", 1, ""),
        ("! grep needle notes.txt", 1, ""),
    ],
)
def test_every_other_exit_code_stays_a_failure(
    handler: Callable[..., ToolResult], tmp_path: Path, command: str, code: int, stderr: str
) -> None:
    is_error, text = _run(handler, tmp_path, command, code=code, stderr=stderr)

    assert is_error
    assert f"Exit code: {code}\n" in text


def test_a_search_with_a_match_is_reported_as_before(tmp_path: Path) -> None:
    is_error, text = _run(handle_exec_command, tmp_path, "rg needle", code=0, stdout="a:needle")

    assert not is_error
    assert "Exit code: 0\n" in text


def test_a_search_given_as_a_list_counts_as_one_command(tmp_path: Path) -> None:
    is_error, text = _run(handle_exec_command, tmp_path, ["git", "grep", "a; b\nc"])

    assert not is_error
    assert "Exit code: 1 (no match)\n" in text


@pytest.mark.parametrize(
    ("command", "is_named"),
    [
        ("git status --short", True),
        ("git diff HEAD", True),
        ("git log -3", True),
        ("git show HEAD", True),
        ("git -C sub log", True),
        ("git --no-pager log --oneline -n 5 HEAD -- a.py", True),
        ("git -C sub log && git rev-parse HEAD", False),
        ("cd sub && date && git status --short | head", False),
        ("git log | head -5", False),
        ("git log --stat", False),
        ("git show --stat HEAD", False),
        ("git -c core.pager=cat log", False),
        ("git grep needle", False),
        ("git rev-parse HEAD", False),
        ("git ls-files", False),
        ("git merge-base --is-ancestor a b", False),
    ],
)
def test_the_git_tools_are_recommended_only_for_what_they_can_do(
    tmp_path: Path, command: str, is_named: bool
) -> None:
    _is_error, text = _run(handle_exec_command, tmp_path, command, code=0)

    assert ("git_status, git_diff" in text) is is_named


@_HANDLERS
def test_a_recommendation_comes_once_per_session(
    tmp_path: Path, handler: Callable[..., ToolResult]
) -> None:
    def replies(session: AgentSession) -> list[str]:
        return [
            _run(handler, tmp_path, command, code=0, session=session)[1]
            for command in ("git status", "git log -3", "grep a b", "grep c d")
        ]

    for session in (_session(), _session()):
        status, log, grep, grep_again = replies(session)
        assert "git_status, git_diff" in status
        assert "Note:" not in log
        assert "grep_files" in grep
        assert "Note:" not in grep_again


def _session() -> AgentSession:
    return AgentSession(
        session_id="s",
        run_id="r",
        drain="development",
        capabilities={PROCESS_EXEC_BOUNDED_CAPABILITY, PROCESS_EXEC_UNBOUNDED_CAPABILITY},
    )


def _shown(text: str, *, is_error: bool) -> str:
    item = {
        "type": "mcp_tool_call",
        "id": "item_1",
        "server": "ralph",
        "tool": "exec",
        "arguments": {"command": "git grep needle"},
        "result": {"content": [{"type": "text", "text": text}]},
        "error": None,
        "status": "failed" if is_error else "completed",
    }
    frame = json.dumps({"type": "item.completed", "item": item})
    (line,) = CodexParser().parse(iter([frame]))
    return render_event(
        normalize_event_from_agent_output_line(line, provider=ActivityProvider.CODEX)
    ).plain


def test_the_display_shows_a_search_without_a_match_neutrally(tmp_path: Path) -> None:
    is_error, text = _run(handle_exec_command, tmp_path, "git grep needle")
    shown = _shown(text, is_error=is_error)

    assert "INFO" in shown
    assert "Exit code: 1 (no match)" in shown


@pytest.mark.parametrize(
    ("command", "code", "badge"), [("git grep needle", 2, "FAIL"), ("cat notes.txt", 0, "PASS")]
)
def test_the_display_of_other_results_is_unchanged(
    tmp_path: Path, command: str, code: int, badge: str
) -> None:
    printed = "Command: rg x\nExit code: 1 (no match)\n\nStdout:\n"
    is_error, text = _run(handle_exec_command, tmp_path, command, code=code, stdout=printed)

    assert badge in _shown(text, is_error=is_error)
