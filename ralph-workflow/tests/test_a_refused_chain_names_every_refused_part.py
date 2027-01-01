from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.mcp.tools.coordination import CapabilityDeniedError
from ralph.mcp.tools.exec import handle_exec_command
from ralph.mcp.tools.invalid_params_error import InvalidParamsError
from ralph.mcp.tools.unsafe_exec import PROCESS_EXEC_UNBOUNDED_CAPABILITY, handle_unsafe_exec
from tests.mock_session import MockSession
from tests.mock_workspace_root import MockWorkspaceRoot

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_TOOLS = pytest.mark.parametrize(
    ("handle", "capability"),
    [
        (handle_exec_command, "ProcessExecBounded"),
        (handle_unsafe_exec, PROCESS_EXEC_UNBOUNDED_CAPABILITY),
    ],
)


def _refusal(handle: Callable[..., object], capability: str, root: Path, command: str) -> str:
    with pytest.raises(CapabilityDeniedError) as refused:
        handle(MockSession({capability}), MockWorkspaceRoot(root), {"command": command})
    return str(refused.value)


@_TOOLS
def test_every_refused_part_of_a_chain_is_named(
    tmp_path: Path, handle: Callable[..., object], capability: str
) -> None:
    said = _refusal(
        handle,
        capability,
        tmp_path,
        "cd sub; echo '=== git commit probe ==='; git commit --dry-run; ls && git push",
    )

    assert said.endswith(
        "Refused in this line: `echo === git commit probe ===`, `git commit --dry-run`, "
        "`git push`. Nothing of the line ran."
    )
    assert "'commit'" in said
    assert "'push'" in said


@_TOOLS
def test_a_single_command_is_refused_as_before(
    tmp_path: Path, handle: Callable[..., object], capability: str
) -> None:
    said = _refusal(handle, capability, tmp_path, "git commit --dry-run")

    assert said.startswith("Command 'git'")
    assert "Refused in this line" not in said


def test_a_long_refused_part_is_shortened(tmp_path: Path) -> None:
    command = f"ls; git commit -m {'word ' * 100}"

    said = _refusal(handle_exec_command, "ProcessExecBounded", tmp_path, command)

    assert " …`. Nothing of the line ran." in said
    assert len(said) < 500


@_TOOLS
def test_many_refused_parts_are_counted_instead_of_listed(
    tmp_path: Path, handle: Callable[..., object], capability: str
) -> None:
    lines = "\n".join(f"run('git push {number}') ; git tag{number}" for number in range(300))

    said = _refusal(handle, capability, tmp_path, f"python - <<'X'\n{lines}\nX\n")

    assert len(said) < 3500
    assert "git push 0" in said
    assert " more. Nothing of the line ran." in said


def test_a_malformed_part_does_not_hide_an_earlier_refusal(tmp_path: Path) -> None:
    command = """git push; env -S "a 'b"; git commit"""

    said = _refusal(handle_exec_command, "ProcessExecBounded", tmp_path, command)

    assert "denied by policy" in said
    assert "`git push`" in said


def test_a_malformed_part_before_any_refusal_is_reported_as_malformed(tmp_path: Path) -> None:
    command = """env -S "a 'b"; git push"""

    with pytest.raises(InvalidParamsError, match="Malformed"):
        handle_exec_command(
            MockSession({"ProcessExecBounded"}), MockWorkspaceRoot(tmp_path), {"command": command}
        )
