from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.tools import ExecJobRegistry, handle_exec_wait
from ralph.mcp.tools.exec import handle_exec_command

if TYPE_CHECKING:
    from ralph.mcp.tools.coordination import ToolResult

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(20)]

_STOPPED = "still running in the background"


class _Session:
    session_id = "background-notice"
    run_id = "run"
    drain = "development"

    def check_capability(self, capability: str) -> object:
        del capability
        return "approved"


class _Workspace:
    def __init__(self, root: Path) -> None:
        self.root = root


def _said(result: ToolResult) -> str:
    return "\n".join(str(block) for block in result.content)


def _run(tmp_path: Path, command: str) -> str:
    registry = ExecJobRegistry(auto_register_runtime_hooks=False)
    return _said(
        handle_exec_command(
            _Session(),
            _Workspace(tmp_path),
            {"command": command, "timeout_ms": 15_000},
            registry=registry,
        )
    )


def test_a_command_that_leaves_work_behind_says_it_was_stopped(tmp_path: Path) -> None:
    said = _run(tmp_path, "nohup sleep 30 > log 2>&1 & echo started")

    assert "started" in said
    assert _STOPPED in said
    assert "exec_wait" in said


def test_a_command_that_finishes_its_work_says_nothing(tmp_path: Path) -> None:
    said = _run(tmp_path, "sleep 0.1 & wait; echo finished")

    assert "finished" in said
    assert _STOPPED not in said


def test_waiting_on_a_job_reports_the_stopped_work_too(tmp_path: Path) -> None:
    registry = ExecJobRegistry(auto_register_runtime_hooks=False)
    job_id = registry.start(
        ["sh", "-c", "nohup sleep 30 > log 2>&1 & echo started"],
        cwd=str(tmp_path),
        timeout_ms=15_000,
        capability="ProcessExecBounded",
    )

    said = _said(
        handle_exec_wait(_Session(), None, {"job_id": job_id, "wait_ms": 10_000}, registry=registry)
    )

    assert "started" in said
    assert _STOPPED in said
