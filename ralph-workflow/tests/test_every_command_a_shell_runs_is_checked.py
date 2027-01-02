from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.mcp.tools.coordination import CapabilityDeniedError
from ralph.mcp.tools.exec import CompletedProcessAdapter, ExecRunDeps, handle_exec_command
from ralph.mcp.tools.unsafe_exec import handle_unsafe_exec
from tests.mock_session import MockSession
from tests.mock_workspace_root import MockWorkspaceRoot

if TYPE_CHECKING:
    from pathlib import Path

_PLACES = [
    "ls > $(X)",
    "ls >| $(X)",
    "ls 2>> a$(X)",
    "ls > `X`",
    'ls > "a$(X)b"',
    "ls > ${A:-$(X)}",
    "ls > $(echo $(X))",
    "ls < <(X)",
    "echo <(X) | cat",
    "ls | tee >(X)",
    "cat <<< $(X)",
    'cat <<< "`X`"',
    "A=$(X) ls",
    'A="$(X)"; ls',
    "a=(1 $(X)); ls",
    "ls | grep $(X)",
    'ls | grep "a $(echo "$(X)")"',
    "echo $((1 + $(X))) | cat",
    "echo \\;$(X) | cat",
    "ls # its\necho $(X)",
    "echo \\ #$(X) | cat",
    "echo ${A:- <<'E'\n}$(X)",
    "echo $'a\\'$(X)'b' | cat",
    "cat <<E\nit's $(X)\nE",
    "cat <<'A' <<B\na\nA\n$(X)\nB",
    "cat > $(X) <<'E'\na\nE",
]
_SHELL_SYNTAX = [
    "(X) | cat",
    "(ls; X)",
    "{ X; }",
    "if true; then X; fi",
    "if X; then ls; fi",
    "while ! X; do ls; done",
    "case a in a) X;; esac",
    "case a in b) ls;; a) X;; esac",
    "f() { X; }; f",
    "time X | cat",
]
_REFUSED = ["git push", "git branch new", "git gc", "sudo ls", "docker ps", "ssh a@b", "rm -rf /"]
_ONLY_TEXT = [
    "echo '$(X)' | cat",
    "echo '`X`' > a",
    "ls | grep '<(X)'",
    "ls | cat # $(X)",
]
_HARMLESS = [
    "git log > log.txt",
    "git log 2>&1 | cat",
    "git status >/dev/null 2>&1; ls",
    "head=$(git rev-parse HEAD); echo $head",
    "ls > $(git rev-parse --short HEAD).txt",
    "diff <(git show HEAD:a) a",
    "cat > a.py <<'E'\nprint('$(sudo ls)')\nE",
    "for i in $(seq 3); do echo $i; done",
    'echo "$((1 << 2))" | cat',
    "case $(uname) in Linux) ls;; *) echo no;; esac",
    "(cd src && ls) | head",
]


def _runs(tmp_path: Path, line: str) -> list[list[str]]:
    started: list[list[str]] = []

    def runner(argv: list[str], _cwd: Path, _timeout: float | None) -> CompletedProcessAdapter:
        started.append(argv)
        return CompletedProcessAdapter(stdout=b"", stderr=b"", returncode=0)

    handle_exec_command(
        MockSession({"ProcessExecBounded"}),
        MockWorkspaceRoot(tmp_path),
        {"command": line},
        ExecRunDeps(runner=runner),
    )
    return started


@pytest.mark.parametrize("command", _REFUSED)
@pytest.mark.parametrize("place", _PLACES + _SHELL_SYNTAX)
def test_a_refused_command_is_refused_wherever_the_shell_runs_it(
    tmp_path: Path, place: str, command: str
) -> None:
    with pytest.raises(CapabilityDeniedError):
        _runs(tmp_path, place.replace("X", command))


@pytest.mark.parametrize("place", _PLACES + _SHELL_SYNTAX)
def test_an_allowed_command_runs_in_the_same_places(tmp_path: Path, place: str) -> None:
    line = place.replace("X", "git status")

    assert _runs(tmp_path, line) == [["sh", "-c", line]]


@pytest.mark.parametrize(
    "line", [*(text.replace("X", "sudo ls") for text in _ONLY_TEXT), *_HARMLESS]
)
def test_text_and_ordinary_lines_are_not_refused(tmp_path: Path, line: str) -> None:
    assert _runs(tmp_path, line) == [["sh", "-c", line]]


@pytest.mark.parametrize("place", _PLACES)
def test_unbounded_exec_checks_git_in_the_same_places(tmp_path: Path, place: str) -> None:
    with pytest.raises(CapabilityDeniedError, match="push"):
        handle_unsafe_exec(
            MockSession({"ProcessExecUnbounded"}),
            MockWorkspaceRoot(tmp_path),
            {"command": place.replace("X", "git push")},
        )
