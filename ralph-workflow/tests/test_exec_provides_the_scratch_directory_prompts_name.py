from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.agents.invoke.agent_scratch import SCRATCH_DIR_ENV, scratch_dir
from ralph.mcp.tools.client_tool_names import TOOL_NAME_PREFIX_ENV
from ralph.mcp.tools.coordination import handle_read_env
from ralph.mcp.tools.exec import run_command
from ralph.workspace.fs import FsWorkspace
from tests.coordination_mock_capable_session import MockCapableSession

if TYPE_CHECKING:
    from pathlib import Path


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


def _read_env(root: Path, name: str) -> str:
    result = handle_read_env(MockCapableSession(), FsWorkspace(root), {"name": name})
    return result.content[0].text.removeprefix(f"{name}=")


@pytest.mark.parametrize(
    ("name", "of_the_server"),
    [
        (SCRATCH_DIR_ENV, None),
        (SCRATCH_DIR_ENV, "/another/workspace"),
        ("MY_VAR", "hello"),
        ("GIT_DIR", "/another/.git"),
        (TOOL_NAME_PREFIX_ENV, "prefix_"),
        ("PWD", "/another/workspace"),
        ("MISSING", None),
    ],
)
def test_read_env_answers_what_a_command_would_see(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, of_the_server: str | None
) -> None:
    (tmp_path / ".agent").mkdir()
    monkeypatch.delenv(name, raising=False)
    if of_the_server is not None:
        monkeypatch.setenv(name, of_the_server)

    seen = run_command("printenv", [name], FsWorkspace(tmp_path), 5000).stdout.decode().strip()

    assert _read_env(tmp_path, name) == (seen or "[not found]")


def test_read_env_says_that_each_command_gets_a_temp_folder_of_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TMPDIR", "/of/the/server")

    assert _read_env(tmp_path, "TMPDIR") == "[a private folder, new for each command]"


def test_read_env_still_says_that_a_broker_secret_is_withheld(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RALPH_BROKER_SECRET", "not-a-real-secret")

    assert _read_env(tmp_path, "RALPH_BROKER_SECRET") == "[redacted: broker-owned secret]"
