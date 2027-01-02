from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.git.operations import create_commit
from ralph.phases.agent_commit_fold import (
    FOLDED_AGENT_COMMITS_PREFIX,
    fold_agent_commits_before_integration,
    mark_agent_work_started,
    resume_agent_work,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

pytestmark = [pytest.mark.timeout_seconds(20), pytest.mark.subprocess_e2e]


RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_commits_replayed_on_the_same_start_are_folded": (
        "Swap the first two commits with a sequence editor compatible with BSD and GNU sed."
    ),
}


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ("git", *args), cwd=root, text=True, capture_output=True, check=False, timeout=30
    )
    assert done.returncode == 0, f"git {' '.join(args)}: {done.stderr}"
    return done.stdout.strip()


def _head(root: Path) -> str:
    return _git(root, "rev-parse", "HEAD", "--").split()[0]


def _staged(root: Path, name: str, text: str = "") -> None:
    (root / name).write_text(text or f"{name}\n", encoding="utf-8")
    _git(root, "add", "--", name)


def _plain_commit(root: Path, name: str, subject: str) -> str:
    _staged(root, name)
    _git(root, "commit", "-q", "-m", subject)
    return _head(root)


def _ralph_commit(root: Path, name: str, subject: str) -> str:
    _staged(root, name)
    create_commit(root, subject, expected_head=_head(root))
    return _head(root)


def _target_moves(root: Path, name: str = "other.txt") -> str:
    other = root.parent / "other"
    _git(root, "worktree", "add", "-q", str(other), "main")
    sha = _plain_commit(other, name, "feat: another worktree")
    _git(other, "push", "-q", "origin", "main")
    return sha


def _rebase_until_the_conflict(root: Path) -> None:
    stopped = subprocess.run(
        ("git", "rebase", "-q", "main"),
        cwd=root,
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert stopped.returncode != 0
    assert _git(root, "diff", "--name-only", "--diff-filter=U") == "other.txt"


def _fold(root: Path) -> int:
    return fold_agent_commits_before_integration(root, "main")


def _subjects(root: Path) -> list[str]:
    return _git(root, "log", "--format=%s").split("\n")


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    root = tmp_path / "wt"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    for key, value in (("user.name", "T"), ("user.email", "t@example.com"), ("gc.auto", "0")):
        _git(root, "config", key, value)
    _plain_commit(root, "a.txt", "seed")
    _git(tmp_path, "init", "-q", "--bare", "origin.git")
    _git(root, "remote", "add", "origin", str(tmp_path / "origin.git"))
    _git(root, "push", "-q", "origin", "main")
    _git(root, "checkout", "-q", "-b", "wt-b")
    return root


@pytest.fixture
def announced() -> Iterator[list[str]]:
    seen: list[str] = []
    sink = logger.add(
        seen.append,
        level="WARNING",
        format="{message}",
        filter=lambda record: "land without the commit review" in record["message"],
    )
    yield seen
    logger.remove(sink)


@pytest.mark.parametrize("how", ["rebase", "pull", "cherry-pick"])
def test_agent_commits_moved_onto_the_new_target_are_folded(
    checkout: Path, announced: list[str], how: str
) -> None:
    others = _target_moves(checkout)
    mark_agent_work_started(checkout)
    _plain_commit(checkout, "one.txt", "feat: first step")
    second = _plain_commit(checkout, "two.txt", "feat: second step")
    if how == "rebase":
        _git(checkout, "rebase", "-q", "main")
    elif how == "pull":
        _git(checkout, "pull", "-q", "--rebase", "origin", "main")
    else:
        _git(checkout, "reset", "-q", "--hard", "main")
        _git(checkout, "cherry-pick", f"{second}~1", second)
    _plain_commit(checkout, "three.txt", "feat: third step")
    tip = _head(checkout)

    assert _fold(checkout) == 3

    assert _head(checkout) == others
    assert _git(checkout, "write-tree") == _git(checkout, "rev-parse", f"{tip}^{{tree}}")
    assert _git(checkout, "rev-parse", f"{FOLDED_AGENT_COMMITS_PREFIX}/000001") == tip
    assert announced == []


def test_commits_replayed_on_the_same_start_are_folded(checkout: Path) -> None:
    before = _head(checkout)
    mark_agent_work_started(checkout)
    _plain_commit(checkout, "one.txt", "feat: first step")
    _plain_commit(checkout, "two.txt", "feat: second step")
    _git(
        checkout,
        "-c",
        "user.name=T",
        "-c",
        "sequence.editor=sed -i.bak -e 1h -e 1d -e 2G",
        "rebase",
        "-q",
        "-i",
        before,
    )
    assert _subjects(checkout)[:2] == ["feat: first step", "feat: second step"]

    assert _fold(checkout) == 2

    assert _head(checkout) == before


def test_reviewed_and_earlier_commits_below_a_rebase_stay(
    checkout: Path, announced: list[str]
) -> None:
    _plain_commit(checkout, "person.txt", "docs: a person wrote this")
    _ralph_commit(checkout, "own.txt", "feat: reviewed")
    _target_moves(checkout)
    mark_agent_work_started(checkout)
    _plain_commit(checkout, "one.txt", "feat: agent step")
    _git(checkout, "rebase", "-q", "main")

    assert _fold(checkout) == 1

    assert _subjects(checkout)[:3] == [
        "feat: reviewed",
        "docs: a person wrote this",
        "feat: another worktree",
    ]
    assert announced == []


def test_an_older_commit_of_a_person_the_agent_picked_up_is_not_folded(
    checkout: Path, announced: list[str]
) -> None:
    before = _head(checkout)
    by_hand = _plain_commit(checkout, "person.txt", "docs: a person set this aside")
    _git(checkout, "reset", "-q", "--hard", before)
    _plain_commit(checkout, "start.txt", "docs: before the agents")
    mark_agent_work_started(checkout)
    _git(checkout, "cherry-pick", by_hand)
    tip = _head(checkout)

    assert _fold(checkout) == 0

    assert _head(checkout) == tip
    assert len(announced) == 1


def test_commits_made_by_hand_before_a_resume_stay_when_an_agent_rebases_them(
    checkout: Path, announced: list[str]
) -> None:
    mark_agent_work_started(checkout)
    _plain_commit(checkout, "person.txt", "docs: written by hand")
    _target_moves(checkout)
    resume_agent_work(checkout, "main")
    announced.clear()
    mark_agent_work_started(checkout)
    _plain_commit(checkout, "one.txt", "feat: agent step")
    _git(checkout, "rebase", "-q", "main")

    assert _fold(checkout) == 1

    assert _subjects(checkout)[0] == "docs: written by hand"
    assert announced == []


def test_a_reviewed_commit_squashed_away_is_not_folded_but_announced(
    checkout: Path, announced: list[str]
) -> None:
    _ralph_commit(checkout, "own.txt", "feat: reviewed")
    _target_moves(checkout)
    mark_agent_work_started(checkout)
    _plain_commit(checkout, "one.txt", "feat: agent step")
    _git(checkout, "reset", "-q", "--soft", "HEAD~2")
    _git(checkout, "commit", "-q", "-m", "feat: everything in one")
    _git(checkout, "rebase", "-q", "main")
    tip = _head(checkout)

    assert _fold(checkout) == 0

    assert _head(checkout) == tip
    (message,) = announced
    assert "feat: everything in one" in message


def test_a_reviewed_commit_amended_and_rebased_is_kept_and_announced(
    checkout: Path, announced: list[str]
) -> None:
    _ralph_commit(checkout, "own.txt", "feat: reviewed")
    _target_moves(checkout)
    mark_agent_work_started(checkout)
    _staged(checkout, "own.txt", "changed by the agent\n")
    _git(checkout, "commit", "-q", "--amend", "--no-edit")
    _git(checkout, "rebase", "-q", "main")
    tip = _head(checkout)

    assert _fold(checkout) == 0

    assert _head(checkout) == tip
    (message,) = announced
    assert "feat: reviewed" in message


@pytest.mark.parametrize("pushed", [False, True], ids=["local branch", "pushed branch"])
@pytest.mark.parametrize("how", ["amend", "conflict"])
def test_a_commit_of_a_person_the_agent_rewrote_on_the_new_target_stays_and_is_announced(
    checkout: Path, announced: list[str], *, pushed: bool, how: str
) -> None:
    _staged(checkout, "other.txt", "by hand\n")
    _git(checkout, "commit", "-q", "-m", "docs: a person wrote this")
    if pushed:
        _git(checkout, "push", "-q", "origin", "wt-b")
    mark_agent_work_started(checkout)
    if how == "amend":
        _staged(checkout, "other.txt", "other.txt\n")
        _git(checkout, "commit", "-q", "--amend", "--no-edit")
        _target_moves(checkout, "elsewhere.txt")
        _git(checkout, "rebase", "-q", "main")
    else:
        _plain_commit(checkout, "one.txt", "feat: agent step")
        _target_moves(checkout)
        _rebase_until_the_conflict(checkout)
        _staged(checkout, "other.txt", "both\n")
        _git(checkout, "commit", "-q", "--no-edit")
        _git(checkout, "-c", "core.editor=true", "rebase", "--continue")
    tip = _head(checkout)

    assert _fold(checkout) == 0

    assert _head(checkout) == tip
    assert "docs: a person wrote this" in _subjects(checkout)
    (message,) = announced
    assert "docs: a person wrote this" in message


def test_a_rebased_commit_with_another_author_is_kept(checkout: Path, announced: list[str]) -> None:
    _target_moves(checkout)
    mark_agent_work_started(checkout)
    _staged(checkout, "person.txt")
    _git(checkout, "commit", "-q", "--author=Pat <pat@example.com>", "-m", "docs: by hand")
    _git(checkout, "rebase", "-q", "main")
    tip = _head(checkout)

    assert _fold(checkout) == 0

    assert _head(checkout) == tip
    assert len(announced) == 1


def test_a_file_named_head_does_not_stop_the_fold(checkout: Path) -> None:
    before = _head(checkout)
    mark_agent_work_started(checkout)
    _plain_commit(checkout, "HEAD", "feat: agent step")
    (checkout / "main").write_text("main", encoding="utf-8")

    assert _fold(checkout) == 1

    assert _git(checkout, "rev-parse", "refs/heads/wt-b") == before
