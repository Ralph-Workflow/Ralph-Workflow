from __future__ import annotations

from typing import TYPE_CHECKING

from ralph.agents.invoke.agent_scratch import SCRATCH_DIR_ENV, scratch_dir
from ralph.mcp.tools.exec import run_command
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _scratch_directory_seen_by_a_command(root: Path) -> str:
    result = run_command("printenv", [SCRATCH_DIR_ENV], FsWorkspace(root), 5000)
    return result.stdout.decode().strip()


def test_a_command_run_in_a_workspace_can_use_the_scratch_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(SCRATCH_DIR_ENV, raising=False)
    (tmp_path / ".agent").mkdir()

    assert _scratch_directory_seen_by_a_command(tmp_path) == str(scratch_dir(tmp_path))
    assert scratch_dir(tmp_path).is_dir()


def test_a_directory_that_is_not_a_workspace_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(SCRATCH_DIR_ENV, raising=False)

    assert _scratch_directory_seen_by_a_command(tmp_path) == ""
    assert list(tmp_path.iterdir()) == []
