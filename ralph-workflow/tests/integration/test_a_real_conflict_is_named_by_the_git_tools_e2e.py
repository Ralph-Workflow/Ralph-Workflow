from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from ralph.mcp.tools.git_read import (
    GIT_DIFF_READ_CAPABILITY,
    GIT_STATUS_READ_CAPABILITY,
    handle_git_diff,
    handle_git_status,
)
from tests.mock_session import MockSession
from tests.mock_workspace_root import MockWorkspaceRoot

pytestmark = pytest.mark.subprocess_e2e


def _git(root: Path, *args: str) -> int:
    return subprocess.run(
        ("git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args),
        cwd=root,
        check=False,
        capture_output=True,
    ).returncode


def _merge_with_two_conflicts(tmp_git_repo: Path) -> None:
    shared = tmp_git_repo / "shared.txt"
    shared.write_text("base\n", encoding="utf-8")
    (tmp_git_repo / "gone.txt").write_text("base\n", encoding="utf-8")
    assert _git(tmp_git_repo, "add", ".") == 0
    assert _git(tmp_git_repo, "commit", "-m", "base") == 0
    assert _git(tmp_git_repo, "checkout", "-b", "theirs") == 0
    shared.write_text("theirs\n", encoding="utf-8")
    (tmp_git_repo / "gone.txt").write_text("theirs\n", encoding="utf-8")
    assert _git(tmp_git_repo, "commit", "-am", "theirs") == 0
    assert _git(tmp_git_repo, "checkout", "-") == 0
    shared.write_text("ours\n", encoding="utf-8")
    (tmp_git_repo / "gone.txt").unlink()
    assert _git(tmp_git_repo, "commit", "-am", "ours") == 0
    assert _git(tmp_git_repo, "merge", "theirs") == 1


def _summary_of_the_diff(root: Path, args: list[str]) -> dict[str, object]:
    session = MockSession({GIT_DIFF_READ_CAPABILITY})
    result = handle_git_diff(session, MockWorkspaceRoot(root), {"format": "summary", "args": args})
    return json.loads(result.content[0].text)


def test_a_real_merge_conflict_is_named_by_status_and_diff(tmp_git_repo: Path) -> None:
    _merge_with_two_conflicts(tmp_git_repo)
    session = MockSession({GIT_STATUS_READ_CAPABILITY})
    workspace = MockWorkspaceRoot(tmp_git_repo)

    status = json.loads(
        handle_git_status(session, workspace, {"format": "compact"}).content[0].text
    )
    diff = _summary_of_the_diff(tmp_git_repo, [])

    assert [(card["path"], card["role"]) for card in status["paths"]] == [
        ("gone.txt", "conflicted"),
        ("shared.txt", "conflicted"),
    ]
    assert (status["conflicted_count"], status["staged_count"]) == (2, 0)
    assert diff["files_changed"] == diff["conflicted_count"] == 2
    assert {card["path"]: card["conflicted"] for card in diff["files"]} == {
        "gone.txt": True,
        "shared.txt": True,
    }
    assert next(card["added"] for card in diff["files"] if card["path"] == "shared.txt") > 0
    assert "not reconciled yet" in diff["conflict_note"]


@pytest.mark.parametrize("args", [["-p"], ["--cc"]])
def test_a_conflict_stays_in_the_list_when_the_two_sides_are_shown_combined(
    tmp_git_repo: Path, args: list[str]
) -> None:
    table = tmp_git_repo / "table.tsv"
    table.write_text("1\t2\tan old row\n", encoding="utf-8")
    assert _git(tmp_git_repo, "add", ".") == 0
    assert _git(tmp_git_repo, "commit", "-m", "table") == 0
    _merge_with_two_conflicts(tmp_git_repo)
    table.write_text("1\t2\ta new row\n", encoding="utf-8")

    diff = _summary_of_the_diff(tmp_git_repo, args)

    assert {card["path"]: card.get("conflicted", False) for card in diff["files"]} == {
        "gone.txt": True,
        "shared.txt": True,
        "table.tsv": False,
    }
    assert diff["files_changed"] == 3
    assert diff["conflicted_count"] == 2


@pytest.mark.parametrize("args", [[], ["-p"], ["--cc"]])
def test_a_conflicted_file_that_was_deleted_by_hand_is_still_a_conflict(
    tmp_git_repo: Path, args: list[str]
) -> None:
    _merge_with_two_conflicts(tmp_git_repo)
    (tmp_git_repo / "shared.txt").unlink()

    diff = _summary_of_the_diff(tmp_git_repo, args)

    assert {card["path"]: card.get("conflicted", False) for card in diff["files"]} == {
        "gone.txt": True,
        "shared.txt": True,
    }


def test_a_comparison_of_several_commits_is_no_conflict(tmp_git_repo: Path) -> None:
    _merge_with_two_conflicts(tmp_git_repo)

    diff = _summary_of_the_diff(tmp_git_repo, ["--cc", "HEAD", "theirs", "HEAD~1"])

    assert diff["conflicted_count"] == 0
