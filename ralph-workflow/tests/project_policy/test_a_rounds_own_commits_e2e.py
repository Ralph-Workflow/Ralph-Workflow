from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from git import Repo

from ralph.git.git_command_queue import route_git_method
from ralph.project_policy import open_points
from ralph.project_policy.publication import publish_policy_work
from ralph.project_policy.round_landing import committed_tree, is_tracked_file
from ralph.workspace.fs import FsWorkspace
from ralph.workspace.scope import WorkspaceScope

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(10)]

_POLICY = "docs/ralph-workflow-policy/linting-policy.md"


def _repo(root: Path) -> Repo:
    repo = Repo.init(root, initial_branch="main")
    with repo.config_writer() as config:
        config.set_value("user", "name", "Ralph Test")
        config.set_value("user", "email", "test@ralph.internal")
    _write(root, ".gitignore", ".agent/\n")
    _commit(repo, "start")
    return repo


def _write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _commit(repo: Repo, message: str) -> str:
    route_git_method(repo, "add", ("-A",))
    route_git_method(repo, "commit", ("-q", "-m", message))
    return str(route_git_method(repo, "rev_parse", ("HEAD",))).strip()


def test_only_the_rounds_own_commits_are_recorded(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    scope = WorkspaceScope(root=str(tmp_path), allowed_roots=[str(tmp_path)])
    workspace = FsWorkspace(tmp_path)

    _write(tmp_path, _POLICY, "# Linting\n")
    publish_policy_work(scope, frozenset())
    first = str(route_git_method(repo, "rev_parse", ("HEAD",))).strip()
    _write(tmp_path, "product.txt", "work of another run\n")
    foreign = _commit(repo, "another run")
    _write(tmp_path, _POLICY, "# Linting\n\nmore\n")
    publish_policy_work(scope, frozenset())
    second = str(route_git_method(repo, "rev_parse", ("HEAD",))).strip()

    commits = open_points.load(workspace).commits
    assert commits == (first, second)
    assert foreign not in commits


def test_the_reviewed_tree_is_only_known_without_uncommitted_work(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    clean = committed_tree(tmp_path)
    _write(tmp_path, ".agent/state.json", "{}")

    assert clean
    assert committed_tree(tmp_path) == clean
    _write(tmp_path, "tool.sh", "true\n")
    assert committed_tree(tmp_path) == ""
    _commit(repo, "tool")
    assert committed_tree(tmp_path) not in {"", clean}


def test_only_a_file_of_the_reviewed_commit_counts_as_a_project_file(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _write(tmp_path, "web/app style.css", "a{}\n")
    _commit(repo, "style")
    _write(tmp_path, "web/new.css", "a{}\n")
    route_git_method(repo, "add", ("-A",))

    assert is_tracked_file(tmp_path, "web/app style.css")
    assert is_tracked_file(tmp_path, "./web/app style.css")
    for other in (
        "web/new.css",
        "web",
        "web/",
        "web/*.css",
        ".agent/state.json",
        "../app style.css",
        "the css file web/app style.css",
        "-r",
        "",
    ):
        assert not is_tracked_file(tmp_path, other)
