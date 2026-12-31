from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, NamedTuple

import pytest
from git import Repo

from ralph.git.git_command_queue import route_git_method
from ralph.pipeline.gate_passes import note_gate_pass, passed_on_an_ancestor
from ralph.pipeline.publication_gate import (
    PublicationGateResult,
    PublicationGateRun,
    check_publication_gate,
    publication_gate_feedback,
    red_gate_planning_notice,
)
from ralph.policy.loader import cached_default_policy_bundle

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(15)]

_COMMAND = "make verify"
_RED = PublicationGateRun(1, "[verify] FAILED: lint\n")
_GREEN = PublicationGateRun(0, "3 passed\n")


class _Worktrees(NamedTuple):
    first: Path
    second: Path


def _head(root: Path) -> str:
    with Repo(root) as repo:
        return str(route_git_method(repo, "rev_parse", ("HEAD",))).strip()


def _commit(root: Path, content: str) -> str:
    (root / "app.txt").write_text(content, encoding="utf-8")
    with Repo(root) as repo:
        route_git_method(repo, "add", ("app.txt",))
        route_git_method(repo, "commit", ("-q", "-m", content))
    return _head(root)


@pytest.fixture
def worktrees(tmp_path: Path) -> _Worktrees:
    first = tmp_path / "first"
    first.mkdir()
    second = tmp_path / "second"
    with Repo.init(first, initial_branch="main") as repo:
        with repo.config_writer() as config:
            config.set_value("user", "name", "Ralph Test")
            config.set_value("user", "email", "test@ralph.internal")
        _commit(first, "base")
        route_git_method(repo, "worktree", ("add", "-q", "-b", "second", str(second)))
    return _Worktrees(first, second)


def _gate(root: Path, run: PublicationGateRun, command: str = _COMMAND) -> PublicationGateResult:
    policy = root / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(f"RALPH-FACT: authoritative_verify_command: `{command}`\n", encoding="utf-8")
    result = check_publication_gate(root, _head(root), runner=lambda *_: run)
    assert result is not None
    return result


def _sent_back(root: Path) -> str:
    policy = cached_default_policy_bundle().pipeline
    event = publication_gate_feedback(root, policy, "development_commit")
    return event.detail if event is not None else ""


def test_the_run_that_breaks_an_ancestors_pass_is_sent_back_once(worktrees: _Worktrees) -> None:
    _gate(worktrees.first, _GREEN)
    _commit(worktrees.second, "red")

    _gate(worktrees.second, _RED)
    feedback = _sent_back(worktrees.second)

    assert "it passed on an earlier commit in another worktree" in feedback
    _commit(worktrees.second, "still red")
    _gate(worktrees.second, _RED)
    assert _sent_back(worktrees.second) == ""
    notice = red_gate_planning_notice(worktrees.second)
    assert "already went back to development once" in notice
    assert "nothing is blocked" in notice


def test_after_its_own_pass_a_worktree_has_all_rounds(worktrees: _Worktrees) -> None:
    _gate(worktrees.first, _GREEN)
    _commit(worktrees.second, "red")
    _gate(worktrees.second, _RED)
    assert _sent_back(worktrees.second)
    _commit(worktrees.second, "green")
    _gate(worktrees.second, _GREEN)

    _commit(worktrees.second, "red again")

    result = _gate(worktrees.second, _RED)

    assert (result.route_backs, result.most_rounds) == (0, 5)
    assert _sent_back(worktrees.second)


def test_a_pass_that_is_no_ancestor_counts_for_nothing(worktrees: _Worktrees) -> None:
    _commit(worktrees.first, "elsewhere")
    _gate(worktrees.first, _GREEN)
    _commit(worktrees.second, "red")

    assert _gate(worktrees.second, _RED).never_passed
    assert _sent_back(worktrees.second) == ""


def test_a_pass_of_the_same_commit_points_to_the_worktree_itself(worktrees: _Worktrees) -> None:
    _gate(worktrees.first, _GREEN)

    assert _gate(worktrees.second, _RED).never_passed
    assert _sent_back(worktrees.second) == ""


def test_a_pass_of_another_command_counts_for_nothing(worktrees: _Worktrees) -> None:
    _gate(worktrees.first, _GREEN, "make lint")
    _commit(worktrees.second, "red")

    assert _gate(worktrees.second, _RED).never_passed


@pytest.mark.parametrize("damage", ["missing", "renamed", "a file in its place"])
def test_a_damaged_note_leaves_the_rule_of_a_first_pass(worktrees: _Worktrees, damage: str) -> None:
    _gate(worktrees.first, _GREEN)
    notes = worktrees.first / ".git" / "ralph" / "gate-passes"
    (note,) = notes.glob("*/*")
    command = note.parent
    if damage == "renamed":
        note.rename(command / "main")
    else:
        note.unlink()
        if damage == "a file in its place":
            command.rmdir()
            command.write_text("{", encoding="utf-8")
    _commit(worktrees.second, "red")

    assert _gate(worktrees.second, _RED).never_passed
    assert _gate(worktrees.first, _GREEN).passed


def test_a_note_of_a_commit_git_no_longer_has_is_passed_over(worktrees: _Worktrees) -> None:
    _gate(worktrees.first, _GREEN)
    (note,) = (worktrees.first / ".git" / "ralph" / "gate-passes").glob("*/*")
    note.with_name("f" * 40).touch()
    _commit(worktrees.second, "red")

    assert not _gate(worktrees.second, _RED).never_passed


def test_two_worktrees_that_note_at_once_lose_no_pass(worktrees: _Worktrees) -> None:
    jobs = [(root, _commit(root, f"{root.name} green")) for root in worktrees]

    with ThreadPoolExecutor(len(jobs)) as pool:
        list(pool.map(lambda job: note_gate_pass(job[0], job[1], _COMMAND), jobs))

    notes = (worktrees.first / ".git" / "ralph" / "gate-passes").glob("*/*")
    assert {note.name for note in notes} == {commit for _, commit in jobs}
    for root in worktrees:
        landed = _commit(root, "red")
        assert passed_on_an_ancestor(root, landed, _COMMAND)


def test_only_the_newest_passes_are_kept(worktrees: _Worktrees) -> None:
    _gate(worktrees.first, _GREEN)
    (note,) = (worktrees.first / ".git" / "ralph" / "gate-passes").glob("*/*")
    for number in range(60):
        note.with_name(f"{number:040x}").touch()

    _commit(worktrees.first, "green again")
    _gate(worktrees.first, _GREEN)

    assert len(list(note.parent.iterdir())) == 50
