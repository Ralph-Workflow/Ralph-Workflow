from __future__ import annotations

import shlex
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.tools.coordination import CapabilityDeniedError
from ralph.mcp.tools.exec import CompletedProcessAdapter, ExecRunDeps, handle_exec_command
from tests.mock_session import MockSession
from tests.mock_workspace_root import MockWorkspaceRoot

if TYPE_CHECKING:
    from pathlib import Path

_SHELLS = [
    "bash -c",
    "sh -c",
    "dash -c",
    "/bin/zsh -lc",
    "bash -l -c",
    "bash -euo pipefail -c",
    "bash -c -e",
    "env A=1 bash -c",
    "timeout 10 bash -c",
]
_REFUSED = [
    "sudo ls",
    "ls; docker ps",
    "ls > $(ssh a@b)",
    "(rm -rf /)",
    "sed -i s/a/b/ a.py",
    "sh -c 'sudo ls'",
    "git push",
]


def _run(tmp_path: Path, command: str | list[str]) -> None:
    handle_exec_command(
        MockSession({"ProcessExecBounded"}),
        MockWorkspaceRoot(tmp_path),
        {"command": command},
        ExecRunDeps(
            runner=lambda _argv, _cwd, _timeout: CompletedProcessAdapter(
                stdout=b"", stderr=b"", returncode=0
            )
        ),
    )


@pytest.mark.parametrize("ending", ["", " | cat"])
@pytest.mark.parametrize("text", _REFUSED)
@pytest.mark.parametrize("shell", _SHELLS)
def test_a_refused_command_is_refused_in_the_text_of_a_shell(
    tmp_path: Path, shell: str, text: str, ending: str
) -> None:
    with pytest.raises(CapabilityDeniedError):
        _run(tmp_path, f"{shell} {shlex.quote(text)}{ending}")


def test_a_list_of_words_is_checked_too(tmp_path: Path) -> None:
    with pytest.raises(CapabilityDeniedError, match="sudo"):
        _run(tmp_path, ["bash", "-c", "ls && sudo ls"])


def test_the_refusal_names_the_command_and_what_works(tmp_path: Path) -> None:
    with pytest.raises(CapabilityDeniedError, match="`sed -i s/a/b/ a.py`") as refused:
        _run(tmp_path, "bash -c 'cat a.py && sed -i s/a/b/ a.py'")

    assert "workspace write" in str(refused.value)


def test_a_dollar_escaped_for_the_outer_shell_hides_nothing(tmp_path: Path) -> None:
    with pytest.raises(CapabilityDeniedError, match="sudo"):
        _run(tmp_path, 'bash -c "echo \\$(sudo ls)" | cat')


@pytest.mark.parametrize(
    "command",
    [
        "bash -c 'ls | head -3; echo done'",
        "bash -lc 'for i in 1 2; do echo $i; done'",
        "bash -c \"grep -rn 'sudo ls' docs | head\"",
        "bash run.sh -c 'sudo ls'",
        "echo bash -c 'sudo ls'",
        "bash -c",
        "bash -c 'echo \"it is\" && tar -tf a.tar'",
    ],
)
def test_ordinary_shell_texts_are_not_refused(tmp_path: Path, command: str) -> None:
    _run(tmp_path, command)
