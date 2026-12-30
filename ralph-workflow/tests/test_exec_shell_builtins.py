from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.mcp.tools import ExecJobRegistry
from ralph.mcp.tools.exec import ExecutionError, handle_exec_command, parse_exec_params
from ralph.process.manager import ProcessManager, ProcessManagerPolicy
from tests.mock_session import MockSession
from tests.mock_workspace_root import MockWorkspaceRoot

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from ralph.process.manager import SpawnOptions, SyncProcessLike


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"command": "command -v sh"}, "command -v sh"),
        ({"command": "command -V sh"}, "command -V sh"),
        ({"command": "type sh"}, "type sh"),
        ({"argv": ["command", "-v", "a b"]}, "command -v 'a b'"),
        ({"command": "command", "args": ["-v", "sh"]}, "command -v sh"),
    ],
)
def test_a_lookup_builtin_runs_in_the_shell(params: dict[str, object], expected: str) -> None:
    assert parse_exec_params(params).shell_command == expected


@pytest.mark.parametrize("name", ["$(touch x)", "`touch x`", "$HOME"])
def test_a_looked_up_name_is_not_expanded(name: str) -> None:
    source = parse_exec_params({"argv": ["command", "-v", name]}).shell_command
    assert source == f"command -v '{name}'"


def test_command_does_not_hide_the_program_it_runs() -> None:
    assert parse_exec_params({"command": "command git push"}).shell_command is None


def _no_such_program(command: Sequence[str], _options: SpawnOptions) -> SyncProcessLike:
    raise FileNotFoundError(2, "No such file or directory", command[0])


def _registry_without_programs() -> ExecJobRegistry:
    return ExecJobRegistry(
        process_manager=ProcessManager(
            policy=ProcessManagerPolicy(default_grace_period_s=0.0),
            sync_process_factory=_no_such_program,
        ),
        auto_register_runtime_hooks=False,
        background_sampler=False,
    )


@pytest.mark.parametrize(
    ("command", "hint"),
    [
        ("time make", "without 'time'"),
        ("command make", "without 'command'"),
        ("cd src", "cd dir && make"),
        ("source env.sh", ". ./env.sh && make"),
        ("export A=1", "A=1 make"),
    ],
)
def test_a_builtin_that_is_no_program_gets_a_way_out(
    tmp_path: Path, command: str, hint: str
) -> None:
    with pytest.raises(ExecutionError) as caught:
        handle_exec_command(
            MockSession({"ProcessExecBounded"}),
            MockWorkspaceRoot(tmp_path),
            {"command": command},
            registry=_registry_without_programs(),
        )
    assert "shell builtin" in str(caught.value)
    assert hint in str(caught.value)


def test_a_missing_program_is_not_called_a_builtin(tmp_path: Path) -> None:
    with pytest.raises(ExecutionError) as caught:
        handle_exec_command(
            MockSession({"ProcessExecBounded"}),
            MockWorkspaceRoot(tmp_path),
            {"command": "bin/rspec spec"},
            registry=_registry_without_programs(),
        )
    assert "shell builtin" not in str(caught.value)
