from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.mcp.tools.capability_denied_error import CapabilityDeniedError
from ralph.mcp.tools.exec import handle_exec_command, parse_exec_params
from tests.mock_session import MockSession
from tests.mock_workspace_root import MockWorkspaceRoot

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize(
    "command",
    [
        'env TMPDIR="$RALPH_SCRATCH_DIR" godot --headless',
        'head -c 400 "$RALPH_SCRATCH_DIR/plan.md"',
        "ls ${HOME}/project",
        "ls $HOME",
        "env TMPDIR=\"$RALPH_SCRATCH_DIR\" bash -c 'echo ready'",
    ],
)
def test_a_command_string_with_a_variable_runs_in_the_shell(command: str) -> None:
    assert parse_exec_params({"command": command}).shell_command == command


@pytest.mark.parametrize(
    "params",
    [
        {"command": "grep '$HOME' notes.md"},
        {"command": r"grep \$HOME notes.md"},
        {"command": 'grep "total$" notes.md'},
        {"command": 'awk "{print $1}" notes.md'},
        {"command": ["echo", "$HOME"]},
        {"argv": ["echo", "$HOME"]},
        {"command": "echo", "args": ["$HOME"]},
        {"command": 'bash -c "for i in 1 2; do echo $i; done"'},
        {"command": '/bin/zsh -lc "echo $i"'},
    ],
)
def test_text_that_no_shell_should_expand_stays_as_written(params: dict[str, object]) -> None:
    assert parse_exec_params(params).shell_command is None


def test_literal_arguments_beside_a_command_with_a_variable_stay_literal() -> None:
    parsed = parse_exec_params({"command": "ls $HOME", "args": ["$NOT_EXPANDED"]})
    assert parsed.shell_command == "ls $HOME '$NOT_EXPANDED'"


def test_the_program_receives_the_value(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    result = handle_exec_command(
        MockSession({"ProcessExecBounded"}),
        MockWorkspaceRoot(tmp_path),
        {"command": 'env SEEN="$LANG" printenv SEEN'},
    )
    assert "en_US.UTF-8" in str(result)
    assert not (tmp_path / "$LANG").exists()


@pytest.mark.parametrize("command", ['git push "$REMOTE"', "env A=$HOME git push"])
def test_a_variable_does_not_lift_the_command_policy(tmp_path: Path, command: str) -> None:
    with pytest.raises(CapabilityDeniedError):
        handle_exec_command(
            MockSession({"ProcessExecBounded"}), MockWorkspaceRoot(tmp_path), {"command": command}
        )
