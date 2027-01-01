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


@pytest.mark.parametrize("tool", ["exec", "unsafe_exec"])
@pytest.mark.parametrize(
    "command",
    [
        "git reset${IFS}--hard",
        "git reset$IFS--hard",
        "git reflog${IFS}expire${IFS}--expire=now${IFS}--all",
        "bash -c 'git tag${IFS}v1'",
        "bash -c 'git remote${IFS}add${IFS}o${IFS}u'",
        "git --no-pager${IFS}tag${IFS}v1",
        "git -C .${IFS}tag${IFS}v1",
        "git --git-dir=.git${IFS}tag${IFS}v1",
        "s=reset; git $s --hard",
        's=reset; git "$s" --hard',
        "for s in log status; do git $s; done",
        "git ${s:-tag} v1",
        "git -C sub ${s:-tag} v1",
        "s=; git t${s}ag v1",
        "git $(echo tag) v1",
        'git "$(echo tag)" v1',
        "git `echo tag` v1",
        "x=`date`; git `echo tag` v1",
        "timeout 5 git $s v1",
        "eval 'git $s v1'",
        "(cd sub && git $s v1)",
        "bash <<'EOF'\ngit $s v1\nEOF",
        "git${IFS}tag${IFS}v1",
        "${g:-git} tag v1",
    ],
)
def test_a_hidden_subcommand_is_refused_and_the_way_out_is_named(
    tmp_path: Path, tool: str, command: str
) -> None:
    with pytest.raises(CapabilityDeniedError, match=r"Write .* out, such as git log"):
        _run(tmp_path, tool, command)


@pytest.mark.parametrize("tool", ["exec", "unsafe_exec"])
@pytest.mark.parametrize(
    "command",
    [
        "git show $sha",
        "git show ${sha}:file",
        "git log --oneline ${n:-HEAD}",
        "git -C $D log -1",
        'git -C "$PWD" status',
        "git --git-dir=$c/.git rev-parse HEAD",
        "git diff $(git merge-base main HEAD)",
        "git show `git rev-parse HEAD`",
        "x=`git status`; echo $x",
        "for f in a b; do git log -1 -- $f; done",
        "IFS=,; git log -1",
        "GIT_DIR=$D/.git git log",
        "g=git; echo $g",
        "p=github; $p log",
        "$PYTHON -m pytest",
        "awk '/^diff --git /{print $0}' f",
        "grep -n 'git $s' f",
        "echo 'git ${IFS}x'",
        "cat <<'EOF'\nuse `git $s` here\nEOF",
    ],
)
def test_expansions_in_other_places_still_run(tmp_path: Path, tool: str, command: str) -> None:
    _run(tmp_path, tool, command)


def _run(root: Path, tool: str, command: str) -> None:
    handler, capability = {
        "exec": (handle_exec_command, "ProcessExecBounded"),
        "unsafe_exec": (handle_unsafe_exec, "ProcessExecUnbounded"),
    }[tool]
    handler(
        MockSession({capability}),
        MockWorkspaceRoot(root),
        {"command": command},
        ExecRunDeps(runner=lambda *_args, **_kwargs: CompletedProcessAdapter(b"", b"", 0)),
    )
