from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.git.subprocess_runner import run_git
from ralph.testing.repo_structure_git_plumbing import collect_git_plumbing_violations

if TYPE_CHECKING:
    from pathlib import Path


def test_run_git_rejects_git_hook_subcommand() -> None:
    with pytest.raises(ValueError, match="forbids invoking git subcommand 'hook'"):
        run_git(("hook", "run", "pre-commit"), cwd=None, label="test-hook")


def test_run_git_rejects_non_devnull_hooks_path_override() -> None:
    with pytest.raises(ValueError, match="core.hooksPath"):
        run_git(("-c", "core.hooksPath=.githooks", "status"), cwd=None, label="test-hooks-path")


@pytest.mark.subprocess_e2e
def test_a_hook_of_the_repository_does_not_run(tmp_git_repo: Path) -> None:
    hook = tmp_git_repo / ".git/hooks/reference-transaction"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\ntouch '{tmp_git_repo}/hook-ran'\n", encoding="utf-8")
    hook.chmod(0o755)

    updated = run_git(
        ("update-ref", "refs/heads/other", "HEAD"), cwd=tmp_git_repo, label="test-hook"
    )

    assert updated.returncode == 0
    assert not (tmp_git_repo / "hook-ran").exists()


def test_git_plumbing_audit_forbids_porcelain_commit_and_hook_calls() -> None:
    bad_source = (
        "from ralph.git.subprocess_runner import run_git\n"
        "def f(root):\n"
        "    run_git(('commit', '-m', 'x'), cwd=root, label='c')\n"
        "    run_git(('hook', 'run', 'pre-commit'), cwd=root, label='h')\n"
        "    run_git(('-c', 'core.hooksPath=.githooks', 'status'), cwd=root, label='s')\n"
    )
    violations = collect_git_plumbing_violations("ralph/git/sample.py", bad_source)
    assert len(violations) == 3
    assert any("git commit" in v for v in violations)
    assert any("git hook" in v for v in violations)
    assert any("core.hooksPath=.githooks" in v for v in violations)


def test_git_plumbing_audit_allows_plumbing_commands_and_devnull_hooks_path() -> None:
    good_source = (
        "from ralph.git.subprocess_runner import run_git\n"
        "def f(root):\n"
        "    run_git(('write-tree',), cwd=root, label='wt')\n"
        "    run_git(('commit-tree', 'abc'), cwd=root, label='ct')\n"
        "    run_git(('-c', 'core.hooksPath=/dev/null', 'push'), cwd=root, label='p')\n"
    )
    assert collect_git_plumbing_violations("ralph/git/sample.py", good_source) == []
