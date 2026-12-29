from __future__ import annotations

import pytest

from ralph.git.subprocess_runner import run_git
from ralph.testing.repo_structure_git_plumbing import collect_git_plumbing_violations


def test_run_git_rejects_git_hook_subcommand() -> None:
    with pytest.raises(ValueError, match="forbids invoking git subcommand 'hook'"):
        run_git(("hook", "run", "pre-commit"), cwd=None, label="test-hook")


def test_run_git_rejects_non_devnull_hooks_path_override() -> None:
    with pytest.raises(ValueError, match="core.hooksPath"):
        run_git(("-c", "core.hooksPath=.githooks", "status"), cwd=None, label="test-hooks-path")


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
