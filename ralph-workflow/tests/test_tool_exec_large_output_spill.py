from __future__ import annotations

import subprocess
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

import ralph.mcp.tools._exec_output_spill as exec_output_spill
from ralph.mcp.tools._exec_completed_process import _CompletedProcessAdapter
from ralph.mcp.tools.coordination import ToolContent, ToolResult
from ralph.mcp.tools.exec import ExecRunDeps, handle_exec_command
from ralph.mcp.tools.unsafe_exec import handle_unsafe_exec
from tests.mock_session import MockSession
from tests.mock_workspace_root import MockWorkspaceRoot

if TYPE_CHECKING:
    from collections.abc import Callable

_FIRST_LINE = "line-00000000"
_LAST_LINE = "line-00074999"


@lru_cache(maxsize=1)
def _large_body() -> bytes:
    return "".join(f"line-{i:08d}\n" for i in range(75_000)).encode()


def test_large_output_spills_to_file_with_preview(tmp_path: Path) -> None:
    session = MockSession({"ProcessExecBounded"})
    workspace = MockWorkspaceRoot(tmp_path)
    spill_dir = tmp_path / "spill"
    spill_dir.mkdir()
    body = _large_body()

    def fake_runner(
        _argv: list[str], _cwd: Path, _timeout: float | None
    ) -> _CompletedProcessAdapter:
        return _CompletedProcessAdapter(stdout=body, stderr=b"", returncode=0)

    deps = ExecRunDeps(runner=fake_runner, spill_dir=spill_dir)
    result = handle_exec_command(session, workspace, {"command": "make verify"}, deps=deps)

    assert result.is_error is False
    content = result.content[0]
    assert isinstance(content, ToolContent)
    text = content.text

    assert len(text) < len(body)
    assert len(text) < 1_000_000

    spill_files = list(spill_dir.iterdir())
    assert len(spill_files) == 1
    spilled = spill_files[0]
    assert str(spilled) in text

    assert _FIRST_LINE in text
    assert _LAST_LINE in text

    contents = spilled.read_text()
    assert _FIRST_LINE in contents
    assert _LAST_LINE in contents


@pytest.mark.parametrize(
    ("returncode", "truncated", "start"),
    [
        (2, True, "Exit code 2. Output was "),
        (-9, False, "Exit code -9. Output was "),
        (0, True, "Output was "),
        (0, False, "Output was "),
    ],
)
def test_a_cut_output_names_a_failed_exit_before_its_size(
    tmp_path: Path, returncode: int, truncated: bool, start: str
) -> None:
    def fake_runner(
        _argv: list[str], _cwd: Path, _timeout: float | None
    ) -> _CompletedProcessAdapter:
        return _CompletedProcessAdapter(
            stdout=_large_body(), stderr=b"", returncode=returncode, truncated=truncated
        )

    result = handle_exec_command(
        MockSession({"ProcessExecBounded"}),
        MockWorkspaceRoot(tmp_path),
        {"command": "make verify"},
        deps=ExecRunDeps(runner=fake_runner),
    )

    content = result.content[0]
    assert isinstance(content, ToolContent)
    assert content.text.startswith(start)
    assert result.is_error is (returncode != 0)


def test_a_timeout_with_a_long_partial_output_starts_with_the_timeout(tmp_path: Path) -> None:
    def fake_runner(
        argv: list[str], _cwd: Path, _timeout: float | None
    ) -> _CompletedProcessAdapter:
        raise subprocess.TimeoutExpired(argv, 30.0, output=_large_body())

    result = handle_exec_command(
        MockSession({"ProcessExecBounded"}),
        MockWorkspaceRoot(tmp_path),
        {"command": "make verify", "timeout_ms": 30_000},
        deps=ExecRunDeps(runner=fake_runner),
    )

    content = result.content[0]
    assert isinstance(content, ToolContent)
    assert content.text.startswith("Command timed out after 30000ms")
    assert _LAST_LINE in content.text


def test_large_output_spills_inside_workspace_when_no_spill_dir_injected(
    tmp_path: Path,
) -> None:
    session = MockSession({"ProcessExecBounded"})
    workspace = MockWorkspaceRoot(tmp_path)
    body = _large_body()

    def fake_runner(
        _argv: list[str], _cwd: Path, _timeout: float | None
    ) -> _CompletedProcessAdapter:
        return _CompletedProcessAdapter(stdout=body, stderr=b"", returncode=0)

    deps = ExecRunDeps(runner=fake_runner)
    result = handle_exec_command(session, workspace, {"command": "uv run pytest"}, deps=deps)

    content = result.content[0]
    assert isinstance(content, ToolContent)
    text = content.text

    marker = "Full output written to: "
    assert marker in text, text[:500]
    spilled_path = Path(text.split(marker, 1)[1].splitlines()[0].strip())
    assert spilled_path.is_file()
    assert spilled_path.resolve().is_relative_to(tmp_path.resolve()), (
        f"spill {spilled_path} is outside the workspace {tmp_path} — "
        "the agent cannot read it through the workspace-scoped read tools"
    )


def test_spill_write_failure_removes_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FailingFile:
        def __init__(self, fd: int) -> None:
            self._fd = fd

        def __enter__(self) -> FailingFile:
            return self

        def __exit__(self, *_args: object) -> None:
            exec_output_spill.os.close(self._fd)

        def write(self, _text: str) -> None:
            raise OSError("disk full")

    monkeypatch.setattr(
        exec_output_spill.os,
        "fdopen",
        lambda fd, *_args, **_kwargs: FailingFile(fd),
    )

    with pytest.raises(OSError, match="disk full"):
        exec_output_spill.spill_output("output", tmp_path)

    assert list(tmp_path.glob("ralph-exec-*.txt")) == []


def test_small_output_stays_inline_and_does_not_spill(tmp_path: Path) -> None:
    session = MockSession({"ProcessExecBounded"})
    workspace = MockWorkspaceRoot(tmp_path)
    spill_dir = tmp_path / "spill"
    spill_dir.mkdir()

    def fake_runner(
        _argv: list[str], _cwd: Path, _timeout: float | None
    ) -> _CompletedProcessAdapter:
        return _CompletedProcessAdapter(stdout=b"hello world\n", stderr=b"", returncode=0)

    deps = ExecRunDeps(runner=fake_runner, spill_dir=spill_dir)
    result = handle_exec_command(session, workspace, {"command": "echo hello world"}, deps=deps)

    assert result.is_error is False
    content = result.content[0]
    assert isinstance(content, ToolContent)
    assert "hello world" in content.text
    assert list(spill_dir.iterdir()) == []


_LONG_COMMAND = "printf " + "x" * 400


@pytest.mark.parametrize(
    ("handle", "capability"),
    [
        (handle_exec_command, "ProcessExecBounded"),
        (handle_unsafe_exec, "ProcessExecUnbounded"),
    ],
)
@pytest.mark.parametrize(
    ("returncode", "start"), [(2, "Exit code: 2\nCommand: printf "), (0, "Command: printf ")]
)
def test_a_failed_command_with_whole_output_names_its_exit_code_before_the_command(
    tmp_path: Path,
    handle: Callable[..., ToolResult],
    capability: str,
    returncode: int,
    start: str,
) -> None:
    def fake_runner(
        _argv: list[str], _cwd: Path, _timeout: float | None
    ) -> _CompletedProcessAdapter:
        return _CompletedProcessAdapter(stdout=b"", stderr=b"broken\n", returncode=returncode)

    result = handle(
        MockSession({capability}),
        MockWorkspaceRoot(tmp_path),
        {"command": _LONG_COMMAND},
        deps=ExecRunDeps(runner=fake_runner),
    )

    content = result.content[0]
    assert isinstance(content, ToolContent)
    assert content.text.startswith(start)
    assert content.text.count(f"Exit code: {returncode}\n") == 1
    assert "Stderr:\nbroken" in content.text


@pytest.mark.parametrize(
    ("handle", "capability"),
    [
        (handle_exec_command, "ProcessExecBounded"),
        (handle_unsafe_exec, "ProcessExecUnbounded"),
    ],
)
@pytest.mark.parametrize(
    ("stdout", "start"),
    [
        (b"", "Command: rg"),
        (b"0\n" * exec_output_spill.INLINE_OUTPUT_LIMIT_BYTES, "Output was "),
    ],
    ids=["whole", "cut"],
)
def test_a_search_without_a_match_does_not_start_like_a_failure(
    tmp_path: Path,
    handle: Callable[..., ToolResult],
    capability: str,
    stdout: bytes,
    start: str,
) -> None:
    def fake_runner(
        _argv: list[str], _cwd: Path, _timeout: float | None
    ) -> _CompletedProcessAdapter:
        return _CompletedProcessAdapter(stdout=stdout, stderr=b"", returncode=1)

    result = handle(
        MockSession({capability}),
        MockWorkspaceRoot(tmp_path),
        {"command": "rg needle src"},
        deps=ExecRunDeps(runner=fake_runner),
    )

    content = result.content[0]
    assert isinstance(content, ToolContent)
    assert content.text.startswith(start)
    assert "Exit code: 1 (no match)\n" in content.text
    assert not result.is_error
