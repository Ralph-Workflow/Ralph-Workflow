from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.tools.git_read import GIT_DIFF_READ_CAPABILITY, ExecutionError, handle_git_diff
from tests.mock_session import MockSession
from tests.mock_workspace_root import MockWorkspaceRoot

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.subprocess_e2e


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ("git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args),
        cwd=root,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def changed(tmp_git_repo: Path) -> Path:
    (tmp_git_repo / "a.txt").write_text("one\ntwo\n", encoding="utf-8")
    (tmp_git_repo / "b c.txt").write_text("one\n", encoding="utf-8")
    _git(tmp_git_repo, "add", ".")
    _git(tmp_git_repo, "commit", "-m", "base")
    (tmp_git_repo / "a.txt").write_text("one\nthree \n", encoding="utf-8")
    (tmp_git_repo / "b c.txt").write_text("one\ntwo\n", encoding="utf-8")
    return tmp_git_repo


def _summary(root: Path, *args: str) -> dict[str, object]:
    result = handle_git_diff(
        MockSession({GIT_DIFF_READ_CAPABILITY}),
        MockWorkspaceRoot(root),
        {"format": "summary", "args": list(args)},
    )
    return json.loads(result.content[0].text)


@pytest.mark.parametrize(
    "options",
    [
        ("--name-only",),
        ("--name-status",),
        ("--no-patch",),
        ("--check",),
        ("-z",),
        ("-s",),
        ("-sp",),
        ("-ps",),
        ("-sz",),
        ("-sU0",),
        ("-sM",),
        ("--quiet",),
        ("--line-prefix=> ",),
        ("--line-prefix", "> "),
        ("--exit-code",),
    ],
    ids=" ".join,
)
def test_an_option_that_only_changes_the_display_does_not_change_the_counts(
    changed: Path, options: tuple[str, ...]
) -> None:
    summary = _summary(changed, *options)

    assert summary["files"] == [
        {"path": "a.txt", "added": 1, "removed": 1},
        {"path": "b c.txt", "added": 1, "removed": 0},
    ]
    assert [summary[name] for name in ("files_changed", "added", "removed")] == [2, 2, 1]


def test_the_excerpt_still_shows_what_the_option_asks_for(changed: Path) -> None:
    assert _summary(changed, "--name-only")["diff_excerpt"] == "a.txt\nb c.txt\n"


def test_a_file_named_like_an_option_still_selects_that_file(changed: Path) -> None:
    (changed / "--check").write_text("new\n", encoding="utf-8")
    _git(changed, "add", "--", "--check")

    summary = _summary(changed, "--cached", "--name-only", "--", "--check")

    assert summary["files"] == [{"path": "--check", "added": 1, "removed": 0}]


@pytest.mark.parametrize(
    "args",
    [
        ("a.txt",),
        ("HEAD", "a.txt"),
        ("--stat", "a.txt"),
        ("--name-only", "a.txt"),
        ("--line-prefix=> ", "HEAD", "a.txt"),
        ("--name-only", "--", "a.txt"),
    ],
    ids=" ".join,
)
def test_a_path_selects_its_file_with_and_without_dashes(
    changed: Path, args: tuple[str, ...]
) -> None:
    assert _summary(changed, *args)["files"] == [{"path": "a.txt", "added": 1, "removed": 1}]


def test_a_searched_text_that_looks_like_an_option_is_still_searched(changed: Path) -> None:
    (changed / "a.txt").write_text("one\n-s\n", encoding="utf-8")

    assert _summary(changed, "-S", "-s")["files"] == [{"path": "a.txt", "added": 1, "removed": 1}]


def test_the_range_that_a_refused_git_show_names_counts_that_commit(changed: Path) -> None:
    _git(changed, "commit", "-am", "second")

    result = handle_git_diff(
        MockSession({GIT_DIFF_READ_CAPABILITY}),
        MockWorkspaceRoot(changed),
        {"ref": "HEAD~1..HEAD", "format": "summary"},
    )

    assert json.loads(result.content[0].text)["files_changed"] == 2


def test_no_change_is_still_reported_as_zero(changed: Path) -> None:
    assert _summary(changed, "--name-only", "--diff-filter=A")["files_changed"] == 0


@pytest.mark.parametrize("wrong", ["no-such-branch", "--no-such-option", "--name-o"])
def test_a_call_that_git_refuses_is_an_error_and_not_zero_changes(
    changed: Path, wrong: str
) -> None:
    with pytest.raises(ExecutionError, match=wrong.strip("-")):
        _summary(changed, wrong)
