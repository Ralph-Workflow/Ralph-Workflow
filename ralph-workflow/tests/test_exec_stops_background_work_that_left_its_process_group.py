from __future__ import annotations

from typing import TYPE_CHECKING

import psutil
import pytest

from ralph.mcp.tools import ExecJobRegistry
from ralph.mcp.tools.exec import handle_exec_command

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(20)]

_OWN_GROUP = (
    "import os, time; os.setpgid(0, 0); open('pid', 'w').write(str(os.getpid())); time.sleep(30)"
)


class _Session:
    session_id = "own-group"
    run_id = "run"
    drain = "development"

    def check_capability(self, capability: str) -> object:
        del capability
        return "approved"


class _Workspace:
    def __init__(self, root: Path) -> None:
        self.root = root


def _is_running(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


@pytest.mark.parametrize(
    "launch",
    [f'python3 -c "{_OWN_GROUP}" &', f'(python3 -c "{_OWN_GROUP}"; echo done >> log) &'],
    ids=["direct", "in-a-subshell"],
)
def test_work_in_its_own_process_group_is_stopped_and_reported(tmp_path: Path, launch: str) -> None:
    command = f"{launch} while [ ! -s pid ]; do sleep 0.05; done; echo started"

    result = handle_exec_command(
        _Session(),
        _Workspace(tmp_path),
        {"command": command, "timeout_ms": 15_000},
        registry=ExecJobRegistry(auto_register_runtime_hooks=False),
    )

    said = "\n".join(str(block) for block in result.content)
    assert "started" in said
    assert "that work was stopped" in said
    assert not _is_running(int((tmp_path / "pid").read_text(encoding="utf-8")))
