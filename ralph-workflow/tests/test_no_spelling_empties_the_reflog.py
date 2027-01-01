from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from git import Repo

from ralph.mcp.tools.coordination import CapabilityDeniedError
from ralph.mcp.tools.exec import handle_exec_command
from ralph.mcp.tools.unsafe_exec import handle_unsafe_exec
from tests.mock_session import MockSession
from tests.mock_workspace_root import MockWorkspaceRoot

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(20)]

_CHANGING = (
    "git reflog expire --expire=now --all",
    "git reflog delete HEAD@{0}",
    "git reflog drop --all",
    "git reflog \\\nexpire --expire=now --all",
    "git reflog `true` expire --expire=now --all",
    "git reflog $(true) expire --expire=now --all",
    "bash -c \"git reflog'' expire --expire=now --all\"",
    "bash -c 'git reflog &>/dev/null expire --expire=now --all'",
    "bash -c 'git reflog \\\nexpire --expire=now --all'",
    "bash -c 'git \"reflog\" expire --expire=now --all'",
    "git reflog; git reflog expire --expire=now --all",
    "git -c alias.x='reflog expire --expire=now --all' reflog && git reflog drop --all",
    "echo 'expire --expire=now --all' | xargs git reflog",
    "echo 'expire --expire=now --all' | xargs -n 9 git reflog",
    "echo 'expire --expire=now --all' | xargs env git reflog",
    "echo 'expire --expire=now --all' | xargs /usr/bin/git reflog",
    "echo 'expire --expire=now --all' | xargs git --no-pager reflog",
    "bash -c 'echo expire --expire=now --all | xargs git reflog'",
    "xargs -a words.txt git reflog",
    "xargs git reflog < words.txt",
    "xargs git reflog <<E\nexpire --expire=now --all\nE",
    "echo --output=written | xargs git reflog show",
    "export g='git reflog'; $g expire --expire=now --all",
    "export g='git reflog'\n$g expire --expire=now --all",
    "g='git reflog'; $g expire --expire=now --all",
    "alias g='git reflog'\ng expire --expire=now --all",
    "bash -c 'set -- expire --expire=now --all; git reflog $@'",
    "bash -c 'git reflog \"$@\"' _ expire --expire=now --all",
    "bash -c 'g() { git reflog $*; }; g expire --expire=now --all'",
    "echo expire | while read x; do git reflog $x --expire=now --all; done",
)


@pytest.mark.parametrize("tool", ["exec", "unsafe_exec"])
def test_no_spelling_empties_the_reflog(tmp_git_repo: Path, tool: str) -> None:
    before = _reflog(tmp_git_repo)
    (tmp_git_repo / "words.txt").write_text("expire --expire=now --all\n", encoding="utf-8")
    ran = []

    for command in _CHANGING:
        try:
            _run(tmp_git_repo, tool, command)
        except CapabilityDeniedError as refused:
            assert "git reflog show" in str(refused)
        else:
            ran.append(command)

    assert ran == []
    assert before
    assert not (tmp_git_repo / "written").exists()
    assert _reflog(tmp_git_repo) == before


@pytest.mark.parametrize("command", ["git reflog", "git reflog show -n 1 | cat"])
def test_reading_prints_the_reflog(tmp_git_repo: Path, command: str) -> None:
    newest = _reflog(tmp_git_repo).splitlines()[0]

    assert newest in _run(tmp_git_repo, "exec", command)


def _reflog(root: Path) -> str:
    with Repo(root) as repo:
        return str(repo.git.reflog("show"))


def _run(root: Path, tool: str, command: str) -> str:
    handler, capability = {
        "exec": (handle_exec_command, "ProcessExecBounded"),
        "unsafe_exec": (handle_unsafe_exec, "ProcessExecUnbounded"),
    }[tool]
    result = handler(MockSession({capability}), MockWorkspaceRoot(root), {"command": command})
    return "\n".join(str(getattr(part, "text", "")) for part in result.content)
