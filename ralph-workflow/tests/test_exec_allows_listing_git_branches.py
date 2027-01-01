from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.mcp.tools.coordination import CapabilityDeniedError, ToolResult
from ralph.mcp.tools.exec import ExecRunDeps, apply_exec_policy, handle_exec_command
from ralph.mcp.tools.unsafe_exec import handle_unsafe_exec
from tests.mock_session import MockSession
from tests.mock_workspace_root import MockWorkspaceRoot

if TYPE_CHECKING:
    from pathlib import Path


class _Finished:
    stdout = b"main\n"
    stderr = b""
    returncode = 0
    truncated = False


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["--show-current"],
        ["--list"],
        ["--list", "wt/*", "main"],
        ["-a"],
        ["-r"],
        ["--all", "-vv"],
        ["-v"],
        ["-vv"],
        ["-avv"],
        ["--contains"],
        ["--contains", "HEAD~2"],
        ["-r", "--contains=abc123"],
        ["--list", "-vv", "2"],
        ["--no-contains", "HEAD~2"],
        ["--merged"],
        ["--merged", "main", "-a"],
        ["--no-merged=main"],
        ["--points-at", "HEAD", "wt/*"],
    ],
)
def test_reading_branches_is_allowed(args: list[str]) -> None:
    apply_exec_policy("git", ["branch", *args])
    apply_exec_policy("git", ["-C", "sub", "branch", *args])


@pytest.mark.parametrize(
    "args",
    [
        ["topic"],
        ["topic", "main"],
        ["-v", "topic"],
        ["-vv", "2"],
        ["-f", "main", "HEAD~1"],
        ["-d", "topic"],
        ["-D", "topic"],
        ["-rd", "origin/topic"],
        ["-r", "-d", "origin/topic"],
        ["-a", "--delete", "topic"],
        ["-m", "new"],
        ["-M", "old", "new"],
        ["-c", "copy"],
        ["-u", "origin/main"],
        ["--set-upstream-to=origin/main"],
        ["--unset-upstream"],
        ["--edit-description"],
        ["--track", "topic", "origin/topic"],
        ["--list", "--no-list", "topic"],
        ["-r", "&", "-D", "origin/topic"],
        ["-r", "x)", "-D", "origin/topic"],
        ["-l", "topic"],
        ["--contains", "HEAD", "-D", "topic"],
        ["-a", "topic"],
        ["-vv", "2>&1"],
        ["-a", "2"],
        ["--points-at", "HEAD", "--no-points-at", "topic"],
        ["--merged", "main", "-d", "topic"],
        ["--mergedmain", "topic"],
        *[
            ["--list", word, "--no-list", "topic"]
            for word in (";", "|", "&&", ")", "`", "\n", "a;")
        ],
    ],
)
def test_changing_branches_is_refused_and_names_the_allowed_forms(args: list[str]) -> None:
    with pytest.raises(CapabilityDeniedError, match="branch") as error:
        apply_exec_policy("git", ["branch", *args])

    assert "git branch --list" in str(error.value)


@pytest.mark.parametrize(
    "command",
    [
        "git branch --show-current 2>/dev/null && git status",
        "git branch -r 2>&1 | head -3",
        "git branch --list -vv 2>&1 | head -3",
        "git branch 2>&1",
        "git branch -vv 2>&1",
        "git branch -vv 2>&1 | head -3",
        "git branch -vv 2>/dev/null",
        "git branch -vv 2> /dev/null && git status",
        "git branch -vv > /dev/null 2>&1",
        "git branch -vv &>/dev/null",
        "sh -c 'git branch -vv 2>&1'",
        "sh -c 'git branch; git status'",
        "sh -c 'git branch -vv 2>/dev/null; git status'",
        'echo "$(git branch -vv 2>&1)"',
        "git branch --list '*topic*'",
        'echo "on $(git branch --show-current)"',
        "current=$(git branch --show-current 2>/dev/null); echo $current",
        "sh -c 'git branch -a; git status'",
        'bash -c "git log -3 | wc -l; git branch --contains 06789ecd 2>&1 | cat | head -3"',
        'bash -c "git branch --contains 06789ecd | cat; echo ---; git log 06789ecd -3 | cat"',
        "git branch --merged main | head -3",
        "git branch --list 'wt/*' && ls -l",
    ],
)
def test_a_branch_listing_runs_inside_a_shell_command(tmp_path: Path, command: str) -> None:
    result = _run_exec(tmp_path, command)

    assert result.is_error is False


@pytest.mark.parametrize(
    "command",
    [
        "git branch --show-current | xargs git branch -D",
        "git branch --show-current && git branch topic",
        "git branch -vv 2 && git status",
        "git branch -vv 2 >/dev/null",
        "git branch -vv '2>&1'",
        r"git branch -vv 2\>/dev/null",
        r"git branch \ 2>&1",
        "git branch 2>&1 topic",
        "git branch topic 2>&1",
        "git branch topic2>&1",
        "git branch -D topic 2>/dev/null",
        "git branch > 2>&1 topic",
        "git branch -vv 2>branches.log",
        r"git branch \|",
        "git branch -r '|' -d origin/topic",
        'git branch -a "&&" -D topic',
        "sh -c 'git branch -vv 2>branches.log'",
        "sh -c 'git branch topic 2>&1'",
        "sh -c 'git branch>&1 topic'",
        "sh -c 'git branch topic; ls --list'",
        "sh -c 'git branch topic & --list'",
        """sh -c 'git branch -vv "2>&1"'""",
        "sh -c 'git branch -a; git branch -D topic'",
        """sh -c 'git branch -r "-d" origin/topic'""",
        """sh -c 'git branch --list "--no-list" topic'""",
        """my-wrapper "run git branch --list ';' --no-list topic" """,
        """my-wrapper "run git branch --list \\\\; --no-list topic" """,
        "my-wrapper 'run git branch --list >&log --no-list topic'",
        "my-wrapper 'run git branch --list 2>&1 --no-list topic; ls'",
        "my-wrapper 'run git branch --list &>log --no-list topic; ls'",
        "my-wrapper 'run git branch --list >| log --no-list topic; ls'",
        "git branch --list ';' --no-list topic",
        r"git branch --list \; --no-list topic",
        "git branch --list 2>&1 --no-list topic",
        "git branch --list >| log --no-list topic",
        "git branch --list $(ls) --no-list topic",
        "git branch --contains HEAD | cat; git branch topic",
        "git branch --contains HEAD -3 | cat",
        "git branch -a topic | cat",
        """sh -c 'git branch --list ";" --no-list topic'""",
        """bash -c "git branch --list '|' --no-list topic" """,
        'echo "$(git branch topic)"',
    ],
)
def test_a_branch_change_inside_a_shell_command_is_refused(tmp_path: Path, command: str) -> None:
    with pytest.raises(CapabilityDeniedError, match="branch"):
        _run_exec(tmp_path, command)


def _run_exec(tmp_path: Path, command: str) -> ToolResult:
    return handle_exec_command(
        MockSession({"ProcessExecBounded"}),
        MockWorkspaceRoot(tmp_path),
        {"command": command},
        ExecRunDeps(runner=lambda _argv, _cwd, _timeout: _Finished()),
    )


def test_unbounded_exec_reads_branches_with_a_redirect(tmp_path: Path) -> None:
    session = MockSession({"ProcessExecUnbounded"})
    workspace = MockWorkspaceRoot(tmp_path)
    deps = ExecRunDeps(runner=lambda _argv, _cwd, _timeout: _Finished())

    result = handle_unsafe_exec(session, workspace, {"command": "git branch -vv 2>&1"}, deps)

    assert result.is_error is False
    with pytest.raises(CapabilityDeniedError, match="branch"):
        handle_unsafe_exec(session, workspace, {"command": "git branch topic 2>&1"}, deps)


@pytest.mark.parametrize("subcommand", ["commit", "push", "checkout"])
@pytest.mark.parametrize("ending", [";", ">/dev/null", "&&", "|", ")"])
def test_a_blocked_subcommand_is_refused_when_shell_syntax_touches_it(
    tmp_path: Path, subcommand: str, ending: str
) -> None:
    with pytest.raises(CapabilityDeniedError, match=subcommand):
        _run_exec(tmp_path, f"sh -c '(git {subcommand}{ending} true'")


@pytest.mark.parametrize(
    "command",
    [
        'rg -n -i "deploy key|git clone|run.*VM" docs | head -5',
        'grep -rn -E "git init|git clone|mktmpdir" spec --include="*.rb" | head',
        'grep -rnE "def stage_|git add|\\"add\\"|\'add\'" src 2>/dev/null',
        "cd src && /usr/bin/rg -A 3 'git push' .",
        "rg -ne 'git push' -e 'svn commit' src",
        "rg --regexp='git push' src",
        "rg -- 'git push$' src",
    ],
)
def test_a_git_command_in_a_search_pattern_is_only_text(tmp_path: Path, command: str) -> None:
    assert _run_exec(tmp_path, command).is_error is False


def test_a_search_given_as_an_argument_list_may_name_a_git_command(tmp_path: Path) -> None:
    result = handle_exec_command(
        MockSession({"ProcessExecBounded"}),
        MockWorkspaceRoot(tmp_path),
        {"command": "rg", "args": ["git clone|x", "docs"]},
        ExecRunDeps(runner=lambda _argv, _cwd, _timeout: _Finished()),
    )

    assert result.is_error is False


@pytest.mark.parametrize(
    "command",
    [
        'grep -rn "tmp_dir\\|`git push`" spec',
        'rg "$(git push)" docs',
        'rg "x" $(git push)',
        "rg --pre 'git push' x docs",
        "rg --pre=sh 'git push' docs",
        "rg x docs; git push",
        "rg 'git push' docs && git push",
        "rg git\ngit push",
        "echo 'git push' | sh",
        "sh -c 'git push' rg",
        "echo $'\\'' ' ; rg ' ; git push ; echo '",
        "true # '\n' ; rg '\n git push \n # '",
    ],
)
def test_a_git_command_that_a_search_would_run_is_refused(tmp_path: Path, command: str) -> None:
    with pytest.raises(CapabilityDeniedError, match="push"):
        _run_exec(tmp_path, command)


@pytest.mark.parametrize(
    ("line", "changes"),
    [
        ("git branch --list | head -3", False),
        ("git branch --merged main 2>&1 | head -3", False),
        ("git branch --list &>log; ls -l", False),
        ("git branch --list >| log; ls -l", False),
        ("git branch --list ';' --no-list topic", True),
        ("git branch --list 2>&1 --no-list topic", True),
        ("git branch --list &>log --no-list topic; ls", True),
        ("git branch --list >| log --no-list topic; ls", True),
        ("git branch --list $(ls) --no-list topic", True),
    ],
)
def test_a_script_is_named_only_if_it_changes_branches(
    tmp_path: Path, line: str, *, changes: bool
) -> None:
    (tmp_path / "branches.sh").write_text(f"#!/bin/sh\n{line}\n")

    answer = str(_run_exec(tmp_path, "sh branches.sh"))

    assert ("contains version-control commands" in answer) is changes
