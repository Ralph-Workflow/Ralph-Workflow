from __future__ import annotations

import json
import shlex
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.tools.coordination import (
    CapabilityDeniedError,
    InvalidParamsError,
    ToolContent,
    ToolResult,
)
from ralph.mcp.tools.exec import (
    CompletedProcessAdapter,
    ExecRunDeps,
    handle_exec_command,
    parse_exec_params,
)
from tests.mock_session import MockSession
from tests.mock_workspace_root import MockWorkspaceRoot

if TYPE_CHECKING:
    from pathlib import Path

_NOTE = "the whole command was in `command` and again in `args`"
_LINES = [
    "git log --oneline -3 06789ecd",
    "git merge-base --is-ancestor 06789ecd HEAD",
    "python3 -m unittest script.tests.test_capture",
    "nproc && uptime && free -m",
    "nproc 2>&1 | head -3",
    "ls $HOME",
    "grep -E 'a|b' 'my notes.md'",
    'bash -c "git log --oneline -5 06789ecd 2>&1 | cat; echo ---; git rev-parse HEAD"',
]
_REFUSED = [
    "git push origin main",
    "git commit -m done",
    "git branch topic",
    "git log --oneline -3 && git stash",
    'bash -c "git checkout main"',
    "env A=1 git push",
    "sudo ls",
    "rm -rf /",
]


def _run(tmp_path: Path, params: dict[str, object]) -> tuple[list[list[str]], str]:
    started: list[list[str]] = []

    def runner(argv: list[str], _cwd: Path, _timeout: float | None) -> CompletedProcessAdapter:
        started.append(argv)
        return CompletedProcessAdapter(stdout=b"done\n", stderr=b"", returncode=0)

    result = handle_exec_command(
        MockSession({"ProcessExecBounded"}),
        MockWorkspaceRoot(tmp_path),
        params,
        ExecRunDeps(runner=runner),
    )
    return started, _text(result)


def _text(result: ToolResult) -> str:
    return "\n".join(block.text for block in result.content if isinstance(block, ToolContent))


def _given_twice(line: str) -> list[dict[str, object]]:
    words = shlex.split(line)
    return [
        {"command": line, "args": words},
        {"command": line, "args": json.dumps(words)},
        {"command": line, "args": line},
        {"argv": line, "args": words},
    ]


@pytest.mark.parametrize("form", range(4))
@pytest.mark.parametrize("line", _LINES)
def test_a_command_repeated_in_args_runs_once_and_says_so(
    tmp_path: Path, line: str, form: int
) -> None:
    once, answer = _run(tmp_path, {"command": line})
    assert _NOTE not in answer

    started, answer = _run(tmp_path, _given_twice(line)[form])

    assert started == once
    assert answer.count(_NOTE) == 1


@pytest.mark.parametrize("line", ["ls -la 2>&1\n", "\n  ls -la 2>&1 ", "ls -la\n"])
def test_blank_space_around_the_command_makes_no_difference(tmp_path: Path, line: str) -> None:
    once, _answer = _run(tmp_path, {"command": line})

    started, answer = _run(tmp_path, {"command": line, "args": line.split()})

    assert started == once
    assert _NOTE in answer


def test_a_list_of_words_repeated_in_args_runs_once(tmp_path: Path) -> None:
    words = ["git", "show", "HEAD:a b.txt"]

    started, answer = _run(tmp_path, {"command": words, "args": words})

    assert started == [words]
    assert _NOTE in answer


@pytest.mark.parametrize(
    ("command", "args", "words"),
    [
        ("ls", ["ls"], ["ls", "ls"]),
        ("ls", "ls src", ["ls", "ls", "src"]),
        ("echo a b", ["a", "b"], ["echo", "a", "b", "a", "b"]),
        ("echo a b", ["echo", "b", "a"], ["echo", "a", "b", "echo", "b", "a"]),
        ("echo a", ["echo", "a", "b"], ["echo", "a", "echo", "a", "b"]),
        ("echo a", ["echo a"], ["echo", "a", "echo a"]),
        ("echo a", [], ["echo", "a"]),
    ],
)
def test_any_other_args_are_added_to_the_command(
    tmp_path: Path, command: str, args: object, words: list[str]
) -> None:
    started, answer = _run(tmp_path, {"command": command, "args": args})

    assert started == [words]
    assert _NOTE not in answer


@pytest.mark.parametrize("command", ["bash -c 'ls a'", "sh -lc 'ls a' | head -3"])
@pytest.mark.parametrize(
    "args", [["bash", "-c", "ls b"], '["bash", "-c", "ls b"]', "/bin/sh -c 'ls b'"]
)
def test_two_different_shell_commands_in_one_call_are_refused(
    tmp_path: Path, command: str, args: object
) -> None:
    with pytest.raises(InvalidParamsError, match="two different commands") as refused:
        _run(tmp_path, {"command": command, "args": args})

    assert "two calls" in str(refused.value)


@pytest.mark.parametrize(
    ("command", "args"),
    [
        ("bash", ["-c", "ls a"]),
        ("bash -c", ["ls a"]),
        ("bash -c 'echo $0 $1'", ["a", "b"]),
        ("echo", ["bash", "-c", "ls b"]),
        ("timeout 10", ["bash", "-c", "ls b"]),
    ],
)
def test_arguments_of_a_shell_are_still_added(
    tmp_path: Path, command: str, args: list[str]
) -> None:
    started, _answer = _run(tmp_path, {"command": command, "args": args})

    assert started == [[*shlex.split(command), *args]]


def test_two_lines_are_not_the_same_as_their_words(tmp_path: Path) -> None:
    params: dict[str, object] = {"command": "echo a\necho b", "args": ["echo", "a", "echo", "b"]}

    started, answer = _run(tmp_path, params)

    assert started == [["sh", "-c", "echo a\necho b echo a echo b"]]
    assert _NOTE not in answer


_SCRIPT = "python3 -c \"\nimport sys\nif sys.argv:\n\tprint('a  b')\n\" | head -3"
_SCRIPT_WORDS = ["bash", "-c", _SCRIPT]
_WITH_REAL_LINE_BREAKS = json.dumps(_SCRIPT_WORDS).replace("\\n", "\n").replace("\\t", "\t")


@pytest.mark.parametrize(
    "params",
    [
        {"command": "bash", "args": _WITH_REAL_LINE_BREAKS.replace('"bash", ', "")},
        {"command": _WITH_REAL_LINE_BREAKS},
        {"argv": _WITH_REAL_LINE_BREAKS},
        {"command": shlex.join(_SCRIPT_WORDS), "args": _WITH_REAL_LINE_BREAKS},
        {"command": shlex.join(_SCRIPT_WORDS), "args": json.dumps(_SCRIPT_WORDS)},
        {"command": _WITH_REAL_LINE_BREAKS, "args": json.dumps(_SCRIPT_WORDS)},
    ],
)
def test_a_list_written_as_text_may_hold_real_line_breaks(
    tmp_path: Path, params: dict[str, object]
) -> None:
    started, _answer = _run(tmp_path, params)

    assert started == [_SCRIPT_WORDS]


@pytest.mark.parametrize("hidden", ["true\ngit push", "git\tpush"])
def test_a_line_break_in_a_list_hides_no_refused_command(tmp_path: Path, hidden: str) -> None:
    with pytest.raises(CapabilityDeniedError, match="push"):
        _run(tmp_path, {"command": "bash", "args": f'["-c", "{hidden}"]'})


@pytest.mark.parametrize("args", ['["-c", "echo\nb"', '["-c", "echo\nb]', '["-c" "echo\nb" x]'])
def test_a_list_that_is_not_complete_is_still_refused(tmp_path: Path, args: str) -> None:
    with pytest.raises(InvalidParamsError, match="not a complete one"):
        _run(tmp_path, {"command": "bash", "args": args})


@pytest.mark.parametrize("form", range(4))
@pytest.mark.parametrize("line", _REFUSED)
def test_a_refused_command_stays_refused_when_given_twice(
    tmp_path: Path, line: str, form: int
) -> None:
    with pytest.raises(CapabilityDeniedError) as alone:
        _run(tmp_path, {"command": line})

    with pytest.raises(CapabilityDeniedError) as twice:
        _run(tmp_path, _given_twice(line)[form])

    assert str(twice.value) == str(alone.value)


def test_the_limits_of_a_command_given_twice_stay() -> None:
    limits: dict[str, object] = {"timeout_ms": 5000, "max_runtime_ms": 90000}

    twice = parse_exec_params({"command": "make all", "args": ["make", "all"], **limits})

    assert twice == parse_exec_params({"command": "make all", **limits})
