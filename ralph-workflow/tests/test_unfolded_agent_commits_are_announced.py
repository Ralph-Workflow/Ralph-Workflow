from __future__ import annotations

import shutil
import subprocess
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.git.git_run_result import GitRunResult
from ralph.git.operations import create_commit
from ralph.git.subprocess_runner import GitRunOptions, run_git
from ralph.phases.agent_commit_fold import (
    AGENT_WORK_STOPPED_REF,
    fold_agent_commits,
    fold_agent_commits_before_integration,
    forget_agent_work,
    mark_agent_work_started,
    record_agent_work_stopped,
    resume_agent_work,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

pytestmark = [pytest.mark.timeout_seconds(20), pytest.mark.subprocess_e2e]

RALPH_TEST_CHANGE_REASONS = {
    "test_commits_that_cannot_be_folded_are_announced_once": (
        "Plain rebases, pull --rebase and cherry-picks are now folded, as "
        "tests/test_rebased_agent_commits_are_folded.py checks. The cases here use copies that "
        "cannot be recognized: a new author date or a new subject."
    ),
}

_ANNOUNCED = "without the commit review"


def _run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ("git", *args), cwd=root, text=True, capture_output=True, check=False, timeout=30
    )


def _git(root: Path, *args: str) -> str:
    done = _run(root, *args)
    assert done.returncode == 0, f"git {' '.join(args)}: {done.stderr}"
    return done.stdout.strip()


def _head(root: Path) -> str:
    return _git(root, "rev-parse", "HEAD")


def _staged(root: Path, name: str) -> None:
    (root / name).write_text(f"{name}\n", encoding="utf-8")
    _git(root, "add", "--", name)


def _plain_commit(root: Path, name: str, subject: str) -> str:
    _staged(root, name)
    _git(root, "commit", "-q", "-m", subject)
    return _head(root)


def _ralph_commit(root: Path, name: str, subject: str) -> str:
    _staged(root, name)
    create_commit(root, subject, expected_head=_head(root))
    return _head(root)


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
def warnings() -> Iterator[list[str]]:
    seen: list[str] = []
    sink = logger.add(seen.append, level="WARNING", format="{message}")
    yield seen
    logger.remove(sink)


def _announced(warnings: list[str]) -> list[str]:
    return [message for message in warnings if _ANNOUNCED in message]


def _others_published(root: Path) -> str:
    _git(root, "checkout", "-q", "main")
    sha = _plain_commit(root, "other.txt", "feat: another worktree")
    _git(root, "push", "-q", "origin", "main")
    _git(root, "checkout", "-q", "wt-b")
    return sha


@pytest.mark.parametrize("how", ["redated", "reworded", "merge", "below-ralph"])
def test_commits_that_cannot_be_folded_are_announced_once(
    checkout: Path, warnings: list[str], how: str
) -> None:
    _others_published(checkout)
    mark_agent_work_started(checkout)
    _staged(checkout, "one.txt")
    _git(checkout, "commit", "-q", "--date=2020-01-01T00:00:00Z", "-m", "feat: agent step")
    if how == "redated":
        _git(checkout, "rebase", "-q", "--ignore-date", "main")
    elif how == "reworded":
        copy = _git(checkout, "commit-tree", "HEAD^{tree}", "-p", "main", "-m", "fix: agent step")
        _git(checkout, "reset", "-q", "--hard", copy)
    elif how == "merge":
        _git(checkout, "merge", "-q", "--no-edit", "main")
    else:
        _ralph_commit(checkout, "skill.md", "chore(skills): sync baseline bundle")
    tip = _head(checkout)
    listed = _git(checkout, "log", "-1", "--format=%h %s", "--grep=agent step")

    for _phase in range(3):
        assert fold_agent_commits_before_integration(checkout, "main") == 0
        mark_agent_work_started(checkout)

    (message,) = _announced(warnings)
    assert listed in message
    assert len(message.rstrip("\n").split("\n")) == 1
    assert "another worktree" not in message
    assert "sync baseline bundle" not in message
    assert "logAllRefUpdates" not in message
    assert _head(checkout) == tip


def test_the_rest_below_a_fold_is_announced_too(checkout: Path, warnings: list[str]) -> None:
    mark_agent_work_started(checkout)
    _plain_commit(checkout, "one.txt", "feat: below")
    _ralph_commit(checkout, "skill.md", "chore(skills): sync baseline bundle")
    _plain_commit(checkout, "two.txt", "feat: on top")

    assert fold_agent_commits_before_integration(checkout, "main") == 1

    (message,) = _announced(warnings)
    assert "feat: below" in message
    assert "feat: on top" not in message


@pytest.mark.parametrize("rebased", [False, True])
def test_reviewed_published_and_earlier_commits_are_not_announced(
    checkout: Path, warnings: list[str], rebased: bool
) -> None:
    _plain_commit(checkout, "early.txt", "docs: before the agents")
    _ralph_commit(checkout, "own.txt", "feat: reviewed before")
    _others_published(checkout)
    mark_agent_work_started(checkout)
    _ralph_commit(checkout, "own2.txt", "feat: reviewed since")
    if rebased:
        _git(checkout, "rebase", "-q", "main")
    else:
        _git(checkout, "push", "-q", "origin", "HEAD:refs/heads/shared")
        _plain_commit(checkout, "pushed.txt", "feat: published by the agent")
        _git(checkout, "push", "-q", "origin", "HEAD:refs/heads/shared")

    assert fold_agent_commits_before_integration(checkout, "main") == 0

    assert _announced(warnings) == []


def test_the_commit_review_does_not_announce_commits_of_other_worktrees(
    checkout: Path, warnings: list[str]
) -> None:
    mark_agent_work_started(checkout)
    other = checkout.parent / "other"
    _git(checkout, "worktree", "add", "-q", str(other), "main")
    others = _plain_commit(other, "other.txt", "feat: another worktree")
    _git(checkout, "merge", "-q", "--ff-only", "main")
    _plain_commit(checkout, "one.txt", "feat: agent step")

    assert fold_agent_commits(checkout) == 1

    assert _head(checkout) == others
    assert _announced(warnings) == []


def test_signed_commits_are_folded_and_announced_when_git_shows_signatures(
    checkout: Path, warnings: list[str]
) -> None:
    key = checkout.parent / "key"
    subprocess.run(
        ("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)), check=True, timeout=30
    )
    for name, value in (
        ("gpg.format", "ssh"),
        ("user.signingkey", str(key)),
        ("commit.gpgsign", "true"),
        ("log.showSignature", "true"),
    ):
        _git(checkout, "config", name, value)
    mark_agent_work_started(checkout)
    _plain_commit(checkout, "one.txt", "feat: below")
    _ralph_commit(checkout, "skill.md", "chore(skills): sync baseline bundle")
    _plain_commit(checkout, "two.txt", "feat: on top")

    assert fold_agent_commits_before_integration(checkout, "main") == 1

    (message,) = _announced(warnings)
    assert "feat: below" in message
    assert "sync baseline bundle" not in message
    assert not any("signature" in shown for shown in warnings)


def test_without_a_history_of_head_the_warning_says_what_to_change(
    checkout: Path, warnings: list[str]
) -> None:
    _git(checkout, "config", "core.logAllRefUpdates", "false")
    shutil.rmtree(checkout / ".git/logs")
    mark_agent_work_started(checkout)
    unseen = _plain_commit(checkout, "one.txt", "feat: agent step")
    assert fold_agent_commits_before_integration(checkout, "main") == 0

    (message,) = _announced(warnings)
    assert "feat: agent step" in message
    command = message.rpartition("`git ")[2].partition("`")[0].split()
    _git(checkout, *command)
    mark_agent_work_started(checkout)
    _plain_commit(checkout, "two.txt", "feat: next step")

    assert fold_agent_commits_before_integration(checkout, "main") == 1
    assert _head(checkout) == unseen
    assert len(_announced(warnings)) == 1


@pytest.mark.parametrize("ending", ["stopped", "killed", "killed-after-an-earlier-stop"])
def test_commits_made_by_hand_before_a_resume_are_never_folded(
    checkout: Path, warnings: list[str], ending: str
) -> None:
    mark_agent_work_started(checkout)
    if ending == "killed-after-an-earlier-stop":
        record_agent_work_stopped(checkout)
        resume_agent_work(checkout, "main")
        mark_agent_work_started(checkout)
    _plain_commit(checkout, "one.txt", "feat: agent step")
    if ending == "stopped":
        record_agent_work_stopped(checkout)
    _staged(checkout, "person.txt")
    _git(checkout, "commit", "-q", "-m", "docs: written by hand", "-m", "The full reason.")
    by_hand = _head(checkout)

    for _start in range(2):
        resume_agent_work(checkout, "main")
    assert fold_agent_commits_before_integration(checkout, "main") == 0
    assert _head(checkout) == by_hand
    mark_agent_work_started(checkout)
    _plain_commit(checkout, "two.txt", "feat: agent step after the resume")
    assert fold_agent_commits_before_integration(checkout, "main") == 1

    assert _head(checkout) == by_hand
    (message,) = _announced(warnings)
    assert "feat: agent step;" in message
    assert "docs: written by hand" in message


def test_a_kill_with_uncommitted_work_only_changes_nothing(
    checkout: Path, warnings: list[str]
) -> None:
    before = _head(checkout)
    mark_agent_work_started(checkout)
    _staged(checkout, "one.txt")

    resume_agent_work(checkout, "main")
    _plain_commit(checkout, "two.txt", "feat: after the resume")

    assert fold_agent_commits_before_integration(checkout, "main") == 1
    assert _head(checkout) == before
    assert _announced(warnings) == []


@pytest.mark.parametrize("how", ["amend", "pull"])
def test_agent_commits_a_person_rewrote_after_a_stop_are_kept_and_announced(
    checkout: Path, warnings: list[str], how: str
) -> None:
    _others_published(checkout)
    mark_agent_work_started(checkout)
    _plain_commit(checkout, "one.txt", "feat: agent step")
    record_agent_work_stopped(checkout)
    if how == "amend":
        _staged(checkout, "person.txt")
        _git(checkout, "commit", "-q", "--amend", "--no-edit")
    else:
        _git(checkout, "pull", "-q", "--rebase", "origin", "main")
    rewritten = _head(checkout)

    resume_agent_work(checkout, "main")
    assert fold_agent_commits_before_integration(checkout, "main") == 0

    assert _head(checkout) == rewritten
    (message,) = _announced(warnings)
    assert "feat: agent step" in message


def test_a_resume_without_commits_by_hand_still_folds(checkout: Path, warnings: list[str]) -> None:
    before = _head(checkout)
    mark_agent_work_started(checkout)
    _plain_commit(checkout, "one.txt", "feat: agent step")
    record_agent_work_stopped(checkout)

    for _start in range(2):
        resume_agent_work(checkout, "main")
    assert fold_agent_commits_before_integration(checkout, "main") == 1

    assert _head(checkout) == before
    assert _announced(warnings) == []


@pytest.mark.parametrize("ending", ["fold", "new-run", "agents-start"])
def test_no_stop_outlives_the_work_it_belongs_to(checkout: Path, ending: str) -> None:
    mark_agent_work_started(checkout)
    _plain_commit(checkout, "one.txt", "feat: agent step")
    record_agent_work_stopped(checkout)
    if ending == "fold":
        assert fold_agent_commits_before_integration(checkout, "main") == 1
    elif ending == "new-run":
        forget_agent_work(checkout)
    else:
        mark_agent_work_started(checkout)

    assert _run(checkout, "rev-parse", "--verify", "-q", AGENT_WORK_STOPPED_REF).returncode == 1


def test_a_stop_that_cannot_be_used_up_is_reported(
    checkout: Path, warnings: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    mark_agent_work_started(checkout)
    _plain_commit(checkout, "one.txt", "feat: agent step")
    record_agent_work_stopped(checkout)

    def refused(
        args: tuple[str, ...], *, cwd: Path, label: str, options: GitRunOptions | None = None
    ) -> GitRunResult:
        if args[:2] == ("update-ref", "-d"):
            return GitRunResult(args, 1, stdout="", stderr="refused")
        return run_git(args, cwd=cwd, label=label, options=options)

    monkeypatch.setattr("ralph.phases.agent_commit_fold.run_git", refused)
    mark_agent_work_started(checkout)

    assert any("Could not record" in message and "refused" in message for message in warnings)
