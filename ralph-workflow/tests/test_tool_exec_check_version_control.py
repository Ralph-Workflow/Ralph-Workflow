from __future__ import annotations

from pathlib import Path

import pytest

import ralph.mcp.tools._exec_completed_process as exec_completed_process
from ralph.mcp.tools.coordination import (
    CapabilityDeniedError,
    ToolContent,
    ToolResult,
)
from ralph.mcp.tools.exec import (
    _GIT_BLOCKED_SUBCOMMANDS,
    ExecRunDeps,
    apply_exec_policy,
    check_version_control,
    handle_exec_command,
)
from ralph.mcp.tools.unsafe_exec import (
    PROCESS_EXEC_UNBOUNDED_CAPABILITY,
    handle_unsafe_exec,
)
from tests.mock_session import MockSession
from tests.mock_workspace_root import MockWorkspaceRoot

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_allowed_invocations_are_not_denied": (
        "an unknown subcommand may change the repository, so only known reads are allowed"
    ),
    "test_git_subcommand_blocklist_matches_policy": (
        "revert, checkout-index, update-ref and gc change the repository and join the list"
    ),
    "test_denied_invocations_are_denied": (
        "git reflog without a subcommand only prints the log, so it is allowed; the forms that "
        "delete or rewrite entries stay refused"
    ),
}

_ALLOWED_GIT_SUBCOMMANDS: tuple[str, ...] = (
    "status",
    "diff",
    "log",
    "show",
    "grep",
    "blame",
    "shortlog",
    "describe",
    "rev-parse",
    "rev-list",
    "ls-files",
    "ls-tree",
    "cat-file",
    "whatchanged",
    "name-rev",
    "for-each-ref",
    "show-ref",
    "count-objects",
    "var",
)

_BLOCKED_GIT_SUBCOMMANDS: tuple[str, ...] = (
    "add",
    "am",
    "apply",
    "bisect",
    "branch",
    "checkout",
    "cherry-pick",
    "clean",
    "clone",
    "commit",
    "config",
    "fetch",
    "init",
    "merge",
    "mv",
    "pull",
    "push",
    "rebase",
    "reflog",
    "remote",
    "reset",
    "restore",
    "rm",
    "stash",
    "switch",
    "tag",
    "revert",
    "checkout-index",
    "update-ref",
    "gc",
)

_ALLOWED_INVOCATIONS: tuple[tuple[str, list[str]], ...] = (
    ("git", ["status"]),
    ("git", ["diff"]),
    ("git", ["log", "-n", "5"]),
    ("git", ["show", "HEAD"]),
    ("git", ["grep", "needle"]),
    ("git", ["blame", "file.py"]),
    ("git", ["shortlog", "-n", "10"]),
    ("git", ["describe", "--tags"]),
    ("git", ["rev-parse", "HEAD"]),
    ("git", ["rev-list", "--count", "HEAD"]),
    ("git", ["ls-files"]),
    ("git", ["ls-tree", "HEAD"]),
    ("git", ["cat-file", "-p", "HEAD"]),
    ("git", ["whatchanged", "--since=yesterday"]),
    ("git", ["name-rev", "HEAD"]),
    ("git", ["for-each-ref", "--format=%(refname)"]),
    ("git", ["show-ref"]),
    ("git", ["count-objects", "-v"]),
    ("git", ["var", "GIT_AUTHOR_IDENT"]),
    ("git", ["-C", ".", "status"]),
    ("git", ["--no-pager", "log"]),
    ("git", ["-P", "log"]),
    ("git", ["--git-dir=.git", "log"]),
    ("git", ["--work-tree=/tmp/x", "status"]),
    ("git", []),
    ("git", ["--version"]),
    ("git", ["worktree", "add", "wt", "main"]),
    ("ls", ["-la"]),
    ("echo", ["hello"]),
    ("echo", ["https://github.com/foo/bar"]),
    ("cat", [".gitignore"]),
)

_DENIED_INVOCATIONS: tuple[tuple[str, list[str], str], ...] = (
    ("git", ["push"], "push"),
    ("git", ["push", "origin", "main"], "push"),
    ("git", ["stash"], "stash"),
    ("git", ["stash", "pop"], "stash"),
    ("git", ["checkout", "main"], "checkout"),
    ("git", ["switch", "main"], "switch"),
    ("git", ["restore", "."], "restore"),
    ("git", ["commit", "-m", "msg"], "commit"),
    ("git", ["add", "."], "add"),
    ("git", ["apply", "patch.diff"], "apply"),
    ("git", ["am", "patch"], "am"),
    ("git", ["tag", "v1"], "tag"),
    ("git", ["branch", "x"], "branch"),
    ("git", ["merge", "feat"], "merge"),
    ("git", ["rebase", "main"], "rebase"),
    ("git", ["reset", "--hard"], "reset"),
    ("git", ["fetch", "origin"], "fetch"),
    ("git", ["pull", "origin", "main"], "pull"),
    ("git", ["clone", "url"], "clone"),
    ("git", ["init"], "init"),
    ("git", ["config", "user.name", "x"], "config"),
    ("git", ["remote", "add", "origin", "url"], "remote"),
    ("git", ["reflog", "expire", "--all"], "reflog"),
    ("git", ["clean", "-fd"], "clean"),
    ("git", ["rm", "file"], "rm"),
    ("git", ["mv", "a", "b"], "mv"),
    ("git", ["bisect", "start"], "bisect"),
    ("git", ["revert", "HEAD"], "revert"),
    ("git", ["checkout-index", "-f", "-a"], "checkout-index"),
    ("git", ["update-ref", "refs/heads/main", "HEAD~1"], "update-ref"),
    ("git", ["gc", "--prune=now"], "gc"),
    ("git", ["-c", "alias.x=push", "push"], "push"),
    ("/usr/bin/git", ["push"], "push"),
    ("hg", ["update"], "hg"),
    ("svn", ["commit"], "svn"),
)

_DIFF_WRITE_FLAGS: tuple[tuple[str, ...], ...] = (
    ("--output=/tmp/x",),
    ("--output", "/tmp/x"),
    ("-o", "/tmp/x"),
    ("-o=/tmp/x",),
    ("--ext-diff",),
    ("--textconv",),
    ("--convience-diff",),
)

_READ_ONLY_DIFF_FLAGS: tuple[tuple[str, ...], ...] = (
    ("--stat",),
    ("--name-only",),
    ("--shortstat",),
    ("--staged",),
    ("--unified=3",),
    ("--diff-filter=ACMRT",),
)

_COMPOUND_COMMANDS: tuple[str, ...] = (
    "git status && git push origin main",
    "git push origin main; git status",
)

_SUBSTITUTION_COMMANDS: tuple[str | list[str], ...] = (
    "echo $(git push origin main) | wc -c",
    "echo `git commit -m x` | cat",
    ["sh", "-c", "git push origin main"],
)

_EXEC_GIT_HINT_CASES: tuple[tuple[dict[str, object], tuple[str, ...]], ...] = (
    ({"command": "git", "args": ["status"]}, ("git_status", "git_diff", "git_log", "git_show")),
    ({"command": "git status"}, ("git_status",)),
)

_GREP_INVOCATIONS: tuple[tuple[str, list[str]], ...] = (
    ("grep", ["-r", "needle", "."]),
    ("grep", ["needle", "file"]),
    ("egrep", ["needle", "file"]),
    ("fgrep", ["needle", "file"]),
)

_SCRIPT_CASES: tuple[tuple[str, str, str | None], ...] = (
    (
        "audit.sh",
        "#!/bin/sh\ngit status\necho done\n",
        None,
    ),
    (
        "deploy.sh",
        "#!/bin/sh\ngit status\ngit push origin main\n",
        "Warning: script 'deploy.sh' contains version-control commands",
    ),
)

_UNSAFE_EXEC_HINT_CASES: tuple[tuple[str, bytes, tuple[str, ...], tuple[str, ...]], ...] = (
    ("git status", b"clean", ("git_status", "git_log"), ()),
    ("grep needle file", b"file:1:needle", (), ("grep_files", "explore")),
)


def test_git_subcommand_blocklist_matches_policy() -> None:
    for subcommand in _ALLOWED_GIT_SUBCOMMANDS:
        assert subcommand not in _GIT_BLOCKED_SUBCOMMANDS, (
            f"{subcommand!r} is a read-only git subcommand and must not be blocked"
        )
    for subcommand in _BLOCKED_GIT_SUBCOMMANDS:
        assert subcommand in _GIT_BLOCKED_SUBCOMMANDS, (
            f"{subcommand!r} is a state-mutating git subcommand and must be blocked"
        )
    assert "worktree" not in _GIT_BLOCKED_SUBCOMMANDS, (
        "worktree must stay allowed: Ralph's agent workflow uses worktrees"
    )
    unexpected = sorted(_GIT_BLOCKED_SUBCOMMANDS - frozenset(_BLOCKED_GIT_SUBCOMMANDS))
    assert not unexpected, (
        f"the blocked set must contain exactly the high-risk subcommands; "
        f"unexpected entries: {unexpected}"
    )


def test_allowed_invocations_are_not_denied() -> None:
    for command, args in _ALLOWED_INVOCATIONS:
        reason = check_version_control(command, args)
        assert reason is None, f"{command} {args} must be allowed; got denial reason {reason!r}"


def test_denied_invocations_are_denied() -> None:
    for command, args, fragment in _DENIED_INVOCATIONS:
        reason = check_version_control(command, args)
        assert reason is not None, f"{command} {args} must be denied"
        assert fragment in reason.lower(), (
            f"{command} {args} must be denied naming {fragment!r}; got {reason!r}"
        )


def test_diff_write_flags_are_denied() -> None:
    for flags in _DIFF_WRITE_FLAGS:
        reason = check_version_control("git", ["diff", *flags])
        assert reason is not None, f"git diff {' '.join(flags)} must be denied"
        text = reason.lower()
        assert "diff" in text or "output" in text or "helper" in text, (
            f"git diff {' '.join(flags)} must be denied naming the offending flag; got {reason!r}"
        )


def test_read_only_diff_flags_are_allowed() -> None:
    for flags in _READ_ONLY_DIFF_FLAGS:
        reason = check_version_control("git", ["diff", *flags])
        assert reason is None, (
            f"git diff {' '.join(flags)} must be allowed; got denial reason {reason!r}"
        )


def test_compound_command_with_mutating_git_is_denied(tmp_path: Path) -> None:
    for command in _COMPOUND_COMMANDS:
        assert check_version_control("git", ["status"]) is None, (
            "a whitelisted git subcommand must be admitted on its own"
        )
        with pytest.raises(CapabilityDeniedError, match="git"):
            apply_exec_policy("git", ["push"])
        with pytest.raises(CapabilityDeniedError, match="git"):
            handle_exec_command(
                MockSession({"ProcessExecBounded"}),
                MockWorkspaceRoot(tmp_path),
                {"command": command},
                _deps(stdout=b"clean"),
            )


def test_whitelisted_only_in_pipeline_is_allowed(tmp_path: Path) -> None:
    result = handle_exec_command(
        MockSession({"ProcessExecBounded"}),
        MockWorkspaceRoot(tmp_path),
        {"command": "git status && git log -n 1"},
        _deps(stdout=b"clean"),
    )
    assert result.is_error is False


def test_script_vcs_usage_is_reported(tmp_path: Path) -> None:
    for script_name, script_body, expected_warning in _SCRIPT_CASES:
        script = tmp_path / script_name
        script.write_text(script_body, encoding="utf-8")

        result = handle_unsafe_exec(
            MockSession({PROCESS_EXEC_UNBOUNDED_CAPABILITY}),
            MockWorkspaceRoot(tmp_path),
            {"command": f"bash {script_name}"},
            _deps(stdout=b"clean"),
        )

        assert result.is_error is False, (
            f"running {script_name} must not error; got {_result_text(result)!r}"
        )
        text = _result_text(result)
        if expected_warning is None:
            assert "Warning:" not in text, (
                f"{script_name} runs only a whitelisted git subcommand and must "
                f"not be flagged; got {text!r}"
            )
        else:
            assert expected_warning in text, (
                f"{script_name} runs a mutating git subcommand and must be "
                f"flagged with {expected_warning!r}; got {text!r}"
            )


def test_framework_launcher_with_git_text_is_not_flagged(tmp_path: Path) -> None:
    script = tmp_path / "rails"
    script.write_text("#!/usr/bin/env ruby\n# git metadata is optional\n", encoding="utf-8")

    result = handle_exec_command(
        MockSession({"ProcessExecBounded"}),
        MockWorkspaceRoot(tmp_path),
        {"command": "./rails"},
        _deps(stdout=b"ok"),
    )

    assert result.is_error is False
    assert "Warning:" not in _result_text(result)


def test_mutating_git_in_substitution_is_denied(tmp_path: Path) -> None:
    for command in _SUBSTITUTION_COMMANDS:
        with pytest.raises(CapabilityDeniedError, match="git"):
            handle_exec_command(
                MockSession({"ProcessExecBounded"}),
                MockWorkspaceRoot(tmp_path),
                {"command": command},
                _deps(stdout=b"clean"),
            )


def test_whitelisted_git_appends_git_mcp_hint(tmp_path: Path) -> None:
    for params, required_tokens in _EXEC_GIT_HINT_CASES:
        result = handle_exec_command(
            MockSession({"ProcessExecBounded"}),
            MockWorkspaceRoot(tmp_path),
            params,
            _deps(stdout=b"clean"),
        )
        assert result.is_error is False, f"{params!r} must not error"
        text = _result_text(result)
        for token in required_tokens:
            assert token in text, (
                f"{params!r} must carry the git MCP hint naming {token!r}; got {text!r}"
            )


def test_non_git_command_does_not_emit_git_mcp_hint(tmp_path: Path) -> None:
    result = handle_exec_command(
        MockSession({"ProcessExecBounded"}),
        MockWorkspaceRoot(tmp_path),
        {"command": "ls", "args": []},
        _deps(stdout=b"x"),
    )
    text = _result_text(result)
    assert "git_status" not in text
    assert "git_log" not in text


def test_grep_variants_run_and_emit_explore_hint(tmp_path: Path) -> None:
    for command, args in _GREP_INVOCATIONS:
        result = handle_exec_command(
            MockSession({"ProcessExecBounded"}),
            MockWorkspaceRoot(tmp_path),
            {"command": command, "args": args},
            _deps(stdout=b"file.py:1:matched"),
        )
        assert result.is_error is False, f"{command} {args} must not error"
        text = _result_text(result)
        assert "matched" in text, f"{command} {args} must return the command output"
        assert "grep_files" in text or "explore" in text.lower(), (
            f"{command} {args} must carry the explore hint; got {text!r}"
        )


def test_grep_command_is_not_denied(tmp_path: Path) -> None:
    result = handle_exec_command(
        MockSession({"ProcessExecBounded"}),
        MockWorkspaceRoot(tmp_path),
        {"command": "grep", "args": ["-r", "x", "."]},
        _deps(stdout=b""),
    )
    assert result.is_error is False


def test_unsafe_exec_appends_the_same_hints(tmp_path: Path) -> None:
    for command, stdout, required_all, required_any in _UNSAFE_EXEC_HINT_CASES:
        result = handle_unsafe_exec(
            MockSession({PROCESS_EXEC_UNBOUNDED_CAPABILITY}),
            MockWorkspaceRoot(tmp_path),
            {"command": command},
            _deps(stdout=stdout),
        )
        assert result.is_error is False, f"{command!r} must not error"
        text = _result_text(result)
        for token in required_all:
            assert token in text, f"{command!r} must carry a hint naming {token!r}; got {text!r}"
        if required_any:
            assert any(token in text for token in required_any), (
                f"{command!r} must carry a hint naming one of {required_any!r}; got {text!r}"
            )


def _deps(
    *,
    stdout: bytes = b"",
    stderr: bytes = b"",
    returncode: int = 0,
    truncated: bool = False,
) -> ExecRunDeps:

    def _run(
        _argv: list[str],
        _cwd: Path,
        timeout_seconds: float | None,
    ) -> exec_completed_process._CompletedProcessAdapter:
        del timeout_seconds
        return exec_completed_process._CompletedProcessAdapter(
            stdout=stdout,
            stderr=stderr,
            returncode=returncode,
            truncated=truncated,
        )

    return ExecRunDeps(runner=_run)


def _result_text(result: ToolResult) -> str:
    content = result.content[0]
    assert isinstance(content, ToolContent), (
        f"the handler must answer with a ToolContent block; got {content!r}"
    )
    return content.text


_REFUSED_AS_A_PLAIN_COMMAND: tuple[tuple[str, str], ...] = (
    ("commit", "-m x"),
    ("push", "origin main"),
    ("reset", "--hard"),
    ("clean", "-fd"),
    ("stash", ""),
    ("checkout", "-- ."),
    ("reflog", "expire --all"),
    ("branch", "-D x"),
    ("diff", "--output=x"),
)
_SPELLINGS: tuple[str, ...] = (
    r"bash -c 'git {0} {1}'",
    r"""bash -c 'git "{0}" {1}'""",
    r"""bash -c "git '{0}' {1}" """,
    r"""bash -c 'git ""{0} {1}'""",
    r"""bash -c 'git {0}"" {1}'""",
    r"""bash -c 'g""it {0} {1}'""",
    r"""bash -c '"git" {0} {1}'""",
    r"bash -c 'git \{0} {1}'",
    "bash -c 'git \\\n{0} {1}'",
    'bash -c \'# it"s time\ngit "{0}" {1}\'',
    r"""bash -c 'git -C "my dir" {0} {1}'""",
    r"""bash -c 'git -c "user.name=A B" {0} {1}'""",
    r"""bash -c 'timeout 5 git "{0}" {1}'""",
    r"""bash -c 'cd sub && git "{0}" {1}'""",
    r"""bash -c 'sh -c "git \"{0}\" {1}"'""",
    r"""bash -c "git $'{0}' {1}" """,
    r"""bash -c 'git $"{0}" {1}'""",
    r"""bash -c 'git 2>log {0} {1}'""",
    r"git 2>log {0} {1}",
    r"""watch 'the-wrapper git "{0}" {1}'""",
    "bash <<< 'git {0} {1}'",
    r"""sh <<< 'git "{0}" {1}'""",
    r"""bash -c 'sh <<< "git {0} {1}"'""",
    r"""bash <<< "git '{0}' {1}" """,
    r"""doas -u me sh -c 'git "{0}" {1}'""",
    r"""bash -c 'some-wrapper git "{0}" {1}'""",
    r"""bash -c 'if true; then GIT_DIR=x git "{0}" {1}; fi'""",
    r"""find . -exec sh -c 'git "{0}" {1}' \;""",
    r"""flock lock -c '/usr/bin/git "{0}" {1}'""",
    r"""echo "$(git '{0}' {1})" """,
    r"git -C 'my dir' {0} {1}",
    r"timeout 5 git -C 'my dir' {0} {1}",
)


@pytest.mark.parametrize("tool", ["exec", "unsafe_exec"])
@pytest.mark.parametrize("spelling", _SPELLINGS)
def test_quotes_do_not_hide_a_refused_git_command(tmp_path: Path, tool: str, spelling: str) -> None:
    ran = [
        command
        for subcommand, args in _REFUSED_AS_A_PLAIN_COMMAND
        if not _is_refused(tmp_path, tool, command := spelling.format(subcommand, args))
    ]

    assert ran == []


@pytest.mark.parametrize("tool", ["exec", "unsafe_exec"])
@pytest.mark.parametrize(
    "command",
    [
        r"""bash -c 'git log --format="%h %s" -n 3'""",
        r"""bash -c 'git log --grep="add commit" | head -5'""",
        r"""bash -c 'git -C "my dir" status --short'""",
        r"""bash -c 'git diff -- "a file.py" | grep -c "^+"'""",
        r"""bash -c 'git branch --list "wt-*"'""",
        r"""bash -c 'git show "HEAD:docs/commit guide.md"'""",
        r"""bash -c 'for name in "a b" c; do git log -n 1 -- "$name"; done'""",
        r"""bash -c 'grep -rn "clean up" src; echo "it is done"'""",
        r"""bash -c "echo 'don'\''t' && git status" """,
        r"""python3 -c 'from subprocess import run; run(["git", "status"])'""",
        r"""node -e 'console.log("git"); process.exit(0)'""",
        r"git -C 'my dir' log -n 2",
        r"git log --author='Add Commit'",
        r"""echo 'it is "done"'""",
        r"""echo 'the "git" commit hook'""",
        r"""echo "don't use 'git' push" """,
        'cat > a.py <<\'EOF\'\nrun(["git", "commit"])\nEOF',
        "python3 - <<'EOF'\nprint('git', \"commit\")\nEOF",
        "grep -rn 'git commit' docs",
        r"""grep -rn '"git" commit' docs""",
        r"""rg "git 'push'" src""",
        r"""grep -n "git \"push\"" a.md | head""",
        r"""bash -c 'echo "git"; echo commit'""",
        r"""bash -c 'echo "the git" commit'""",
        r"""bin/tool --message 'feat: hide the "git" commit button'""",
        r"""bin/tool . --message 'the "git" commit button'""",
        r"""bin/tool --message 'Use "git" for this; add tests'""",
        r"""bin/tool --message "docs: explain git's commit flow" """,
        r"""bin/tool --message 'say "git", commit, push'""",
        "bin/tool -m 'git: add a note'",
        "bin/tool -m 'the git-commit skill'",
        "pytest -k 'git and commit'",
        'pytest -k "git or push"',
        "wc -w <<< 'one git status'",
        "ls {docs,tests}",
        "cp docs/{git,commit}.md backup",
        "bash -c 'git log -n 1 -- {a,b}.py'",
        r"""jq '{git,add}' a.json""",
        r"""jq -r '.git "commit"' a.json""",
        r"""node -e 'spawn("git", ["commit"])'""",
    ],
)
def test_ordinary_commands_with_quotes_still_run(tmp_path: Path, tool: str, command: str) -> None:
    assert not _is_refused(tmp_path, tool, command)


@pytest.mark.parametrize("tool", ["exec", "unsafe_exec"])
@pytest.mark.parametrize(
    "command",
    [
        "git reflog",
        "git reflog -n 5",
        "git reflog -5 --date=iso main",
        "git reflog --format='%h %gd %gs' -n 3",
        "git reflog show",
        "git reflog show main -n 3",
        "git reflog show HEAD@{1}",
        "git reflog list",
        "git reflog exists refs/heads/main",
        "git -C sub reflog -n 5",
        "git --no-pager reflog show | head -5",
        "git reflog 2>&1 | head -5",
        "git reflog; git status",
        "git status && git reflog -n 1 && echo expire",
        "git reflog\ngit status",
        "sh -c 'git reflog'",
        "sh -c 'cd sub && git reflog show -n 3 | head -2'",
        "echo $(git reflog)",
    ],
)
def test_reading_the_reflog_is_allowed(tmp_path: Path, tool: str, command: str) -> None:
    assert not _is_refused(tmp_path, tool, command)


@pytest.mark.parametrize("tool", ["exec", "unsafe_exec"])
@pytest.mark.parametrize(
    "command",
    [
        "git reflog expire --expire=now --all",
        "git reflog write refs/heads/a 1 2 x",
        "git reflog something-new",
        "git reflog main",
        "git reflog --unknown",
        "git reflog -n 5 --output=f",
        "git reflog show '--format=a;b' --output=x",
        "bash -c 'git reflog show > f'",
        "git reflog $action",
        "git reflog {expire,--all}",
        "bash -c 'git reflog\nexpire --all'",
        "bash -c 'git reflog >f expire --all'",
        "bash -c 'git reflog & expire'",
    ],
)
def test_a_reflog_command_that_is_not_clearly_a_read_is_refused(
    tmp_path: Path, tool: str, command: str
) -> None:
    assert _is_refused(tmp_path, tool, command)


def _is_refused(root: Path, tool: str, command: str) -> bool:
    handler, capability = {
        "exec": (handle_exec_command, "ProcessExecBounded"),
        "unsafe_exec": (handle_unsafe_exec, PROCESS_EXEC_UNBOUNDED_CAPABILITY),
    }[tool]
    deps = _deps(stdout=b"x")
    try:
        handler(MockSession({capability}), MockWorkspaceRoot(root), {"command": command}, deps)
    except CapabilityDeniedError:
        return True
    return False


@pytest.mark.parametrize("tool", ["exec", "unsafe_exec"])
@pytest.mark.parametrize(
    "command",
    [
        "git {commit,-m,x}",
        "bash -c 'git {commit,-m,x}'",
        "bash -c '{git,commit,-m,x}'",
        "bash -c 'cd sub && {git,push}; ls'",
        "{git,push}",
        "timeout 5 {git,push}",
    ],
)
def test_braces_do_not_hide_a_refused_git_command(tmp_path: Path, tool: str, command: str) -> None:
    assert _is_refused(tmp_path, tool, command)


@pytest.mark.timeout_seconds(2)
@pytest.mark.parametrize("text", ["find " + " " * 40_000, "\n" * 40_000, "a=b " * 10_000])
def test_a_very_long_argument_does_not_hold_up_the_check(text: str) -> None:
    assert check_version_control("bin/tool", ["-m", text]) is None
