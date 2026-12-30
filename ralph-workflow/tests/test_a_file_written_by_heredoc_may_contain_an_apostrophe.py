from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.mcp.tools import ExecJobRegistry
from ralph.mcp.tools.coordination import CapabilityDeniedError, InvalidParamsError
from ralph.mcp.tools.exec import handle_exec_command

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(20)]


class _Session:
    session_id = "heredoc"
    run_id = "run"
    drain = "development"

    def check_capability(self, capability: str) -> object:
        del capability
        return "approved"


class _Workspace:
    def __init__(self, root: Path) -> None:
        self.root = root


def _run(tmp_path: Path, command: str) -> str:
    result = handle_exec_command(
        _Session(),
        _Workspace(tmp_path),
        {"command": command, "timeout_ms": 10_000},
        registry=ExecJobRegistry(auto_register_runtime_hooks=False),
    )
    return "\n".join(str(block) for block in result.content)


@pytest.mark.parametrize(
    "opening",
    ["<<'EOF'", '<<"EOF"', "<<EOF", "<< 'EOF'", "<<-'EOF'"],
)
def test_an_apostrophe_in_the_written_text_is_accepted(tmp_path: Path, opening: str) -> None:
    _run(tmp_path, f"cat > note.md {opening}\none blast's fade; kept\nEOF\necho done")

    assert (tmp_path / "note.md").read_text() == "one blast's fade; kept\n"


def test_commands_after_the_written_text_still_run(tmp_path: Path) -> None:
    said = _run(tmp_path, "cat > a <<'A' && cat > b <<'B'\nit's a\nA\nit's b\nB\ncat a b")

    assert "it's a" in said
    assert "it's b" in said


@pytest.mark.parametrize(
    "body",
    [
        "git stash",
        '"git" stash',
        "g'i't stash",
        "git \\\nstash",
        'git -c "a;b" stash',
        "true && git push",
        "sudo true",
    ],
)
def test_forbidden_commands_in_the_text_are_still_refused(tmp_path: Path, body: str) -> None:
    with pytest.raises(CapabilityDeniedError):
        _run(tmp_path, f"sh <<'EOF'\n# don't\n{body}\nEOF\necho done")


@pytest.mark.parametrize(
    "command",
    [
        "cat > a <<'EOF'\nit's\nEOF\ngit stash",
        "git stash && cat > a <<'EOF'\nit's\nEOF",
        "echo '<<EOF'\ngit stash\nEOF\ncat > a <<'X'\nit's\nX",
    ],
)
def test_forbidden_commands_around_the_text_are_still_refused(tmp_path: Path, command: str) -> None:
    with pytest.raises(CapabilityDeniedError):
        _run(tmp_path, command)


@pytest.mark.parametrize(
    "command",
    [
        "echo 'open && true",
        "cat > a <<'EOF'\nit's never closed",
    ],
)
def test_a_command_with_an_unclosed_quote_or_text_is_still_malformed(
    tmp_path: Path, command: str
) -> None:
    with pytest.raises(InvalidParamsError, match="Malformed"):
        _run(tmp_path, command)
