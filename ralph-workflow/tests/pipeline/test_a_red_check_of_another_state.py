from __future__ import annotations

import json
import os
import time
from typing import TYPE_CHECKING, NamedTuple

import pytest
from git import Repo

from ralph.git.git_command_queue import route_git_method
from ralph.pipeline.gate_analysis_notice import gate_notice_for_analysis
from ralph.pipeline.publication_gate import (
    MAX_PUBLICATION_GATE_FAILURES,
    PublicationGateResult,
    PublicationGateRun,
    check_publication_gate,
    publication_gate_feedback,
    publication_gate_record_path,
    red_gate_planning_notice,
)
from ralph.policy.loader import cached_default_policy_bundle

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(30)]

_RED = PublicationGateRun(1, "[verify] FAILED: lint\n")
_GREEN = PublicationGateRun(0, "3 passed\n")
_ONE_MORE = "there is one more because the check passed since on commit"


class _Worktrees(NamedTuple):
    here: Path
    there: Path


def _git(root: Path, command: str, *args: str) -> str:
    with Repo(root) as repo:
        return str(route_git_method(repo, command, args)).strip()


def _commit(root: Path, content: str) -> str:
    (root / "app.txt").write_text(content, encoding="utf-8")
    _git(root, "add", "app.txt")
    _git(root, "commit", "-q", "-m", content)
    return _git(root, "rev_parse", "HEAD")


def _declare(root: Path, command: str) -> None:
    policy = root / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(f"RALPH-FACT: authoritative_verify_command: `{command}`\n", encoding="utf-8")


@pytest.fixture
def worktrees(tmp_path: Path) -> _Worktrees:
    here, there = tmp_path / "here", tmp_path / "there"
    here.mkdir()
    with Repo.init(here, initial_branch="main") as repo, repo.config_writer() as config:
        config.set_value("user", "name", "Ralph Test")
        config.set_value("user", "email", "test@ralph.internal")
    _declare(here, "make verify")
    _git(here, "add", "docs")
    _commit(here, "base")
    _git(here, "worktree", "add", "-q", "-b", "there", str(there))
    return _Worktrees(here, there)


def _gate(root: Path, run: PublicationGateRun) -> PublicationGateResult:
    result = check_publication_gate(root, _git(root, "rev_parse", "HEAD"), runner=lambda *_: run)
    assert result is not None
    return result


def _sent_back(root: Path) -> str:
    policy = cached_default_policy_bundle().pipeline
    event = publication_gate_feedback(root, policy, "development_commit")
    return event.detail if event is not None else ""


def _take_over(target: Path, source: Path) -> None:
    _git(target, "merge", "-q", "--ff-only", _git(source, "rev_parse", "HEAD"))


def _red(root: Path, rounds: int) -> str:
    _gate(root, _GREEN)
    for number in range(rounds):
        _commit(root, f"red {number}")
        _gate(root, _RED)
        assert _sent_back(root)
    return _git(root, "rev_parse", "HEAD")


def _pass_there(worktrees: _Worktrees, content: str) -> str:
    _take_over(worktrees.there, worktrees.here)
    commit = _commit(worktrees.there, content)
    assert _gate(worktrees.there, _GREEN).passed
    return commit


def _note_of(worktrees: _Worktrees, commit: str) -> Path:
    (note,) = (worktrees.here / ".git" / "ralph" / "gate-passes").glob(f"*/{commit}")
    return note


def _change_record(root: Path, **fields: object) -> None:
    path = publication_gate_record_path(root)
    record: dict[str, object] = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**record, **fields}), encoding="utf-8")


def _asks_to_check_first(notice: str) -> bool:
    return (
        "THE VERIFY COMMAND WAS RED ON ANOTHER STATE" in notice
        and "It was not checked on the current state" in notice
        and "Check first: run the steps named here once on their own" in notice
        and "Plan the repair as an early unit" not in notice
    )


def _only_tells_of_a_pass(notice: str, worktrees: _Worktrees, subject: str) -> bool:
    passed = _git(worktrees.there, "rev_parse", "--short", "HEAD")
    return (
        "THE VERIFY COMMAND PASSED ON THE CURRENT STATE" in notice
        and f'passed in another worktree on commit {passed} "{subject}", ' in notice
        and "ago, not checked here. Its last run here failed (exit 1) on " in notice
        and "plan no repair for the older result" in notice
        and "Plan the repair as an early unit" not in notice
        and "Check first" not in notice
    )


@pytest.mark.parametrize("rounds", [1, MAX_PUBLICATION_GATE_FAILURES])
def test_a_current_state_that_passed_elsewhere_is_told_as_such_and_not_as_red(
    worktrees: _Worktrees, rounds: int
) -> None:
    _red(worktrees.here, rounds)
    _pass_there(worktrees, "repaired")
    _take_over(worktrees.here, worktrees.there)

    assert _only_tells_of_a_pass(red_gate_planning_notice(worktrees.here), worktrees, "repaired")


def test_a_pass_of_a_rebased_commit_with_the_same_tree_counts(worktrees: _Worktrees) -> None:
    _red(worktrees.here, 1)
    _pass_there(worktrees, "repaired")
    _take_over(worktrees.here, worktrees.there)
    _git(worktrees.here, "commit", "-q", "--amend", "-m", "the same content")

    assert _only_tells_of_a_pass(red_gate_planning_notice(worktrees.here), worktrees, "repaired")


@pytest.mark.parametrize("old_record", [True, False])
@pytest.mark.parametrize("rounds", [1, MAX_PUBLICATION_GATE_FAILURES])
def test_a_result_of_another_state_names_its_commit_and_asks_to_check_first(
    worktrees: _Worktrees, rounds: int, old_record: bool
) -> None:
    red = _red(worktrees.here, rounds)
    tree = _git(worktrees.here, "rev_parse", "HEAD^{tree}")
    _change_record(worktrees.here, finished_at=time.time() - 16 * 3600)
    if old_record:
        _change_record(worktrees.here, checked_commit="")
    _commit(worktrees.here, "later")
    _commit(worktrees.here, "latest")

    notice = red_gate_planning_notice(worktrees.here)

    assert _asks_to_check_first(notice)
    subject = f"red {rounds - 1}"
    assert f'on commit {red[:7]} "{subject}", 2 commits ago (tree {tree[:12]}), 16 h ago.' in notice
    assert "- failed step: lint" in notice


@pytest.mark.parametrize("old_record", [True, False])
def test_a_state_that_left_the_history_is_called_so(
    worktrees: _Worktrees, old_record: bool
) -> None:
    red = _red(worktrees.here, 1)
    if old_record:
        _change_record(worktrees.here, checked_commit="")
    (worktrees.here / "app.txt").write_text("rewritten", encoding="utf-8")
    _git(worktrees.here, "commit", "-q", "-a", "--amend", "-m", "rewritten")

    notice = red_gate_planning_notice(worktrees.here)

    place = "an earlier state that" if old_record else f'commit {red[:7]} "red 0", which'
    assert _asks_to_check_first(notice)
    assert f"on {place} is no longer in the history (tree " in notice


def test_every_text_about_a_check_names_the_commit(worktrees: _Worktrees) -> None:
    _gate(worktrees.here, _GREEN)
    commit = _commit(worktrees.here, "broken")
    _gate(worktrees.here, _RED)
    named = f'commit {commit[:7]} "broken"'

    assert named in gate_notice_for_analysis(worktrees.here)
    assert named in red_gate_planning_notice(worktrees.here)
    assert named in _sent_back(worktrees.here)


def test_an_old_record_without_a_time_is_as_old_as_its_file(worktrees: _Worktrees) -> None:
    _red(worktrees.here, 1)
    _change_record(worktrees.here, finished_at=0.0)
    _commit(worktrees.here, "later")
    ended = time.time() - 3 * 86400
    os.utime(publication_gate_record_path(worktrees.here), (ended, ended))

    assert "at least 3 days ago" in red_gate_planning_notice(worktrees.here)


@pytest.mark.parametrize(
    "doubt", ["old note", "damaged note", "uncommitted there", "other command", "uncommitted here"]
)
def test_a_pass_that_proves_nothing_about_this_state_keeps_the_milder_notice(
    worktrees: _Worktrees, doubt: str
) -> None:
    _red(worktrees.here, 1)
    if doubt == "uncommitted there":
        (worktrees.there / "more.txt").write_text("open", encoding="utf-8")
    passed = _pass_there(worktrees, "repaired")
    _take_over(worktrees.here, worktrees.there)
    note = _note_of(worktrees, passed)
    if doubt == "old note":
        note.write_text("", encoding="utf-8")
    elif doubt == "damaged note":
        note.write_bytes(b"\xff\xfe")
    elif doubt == "other command":
        note.parent.rename(note.parent.with_name("0" * 64))
    elif doubt == "uncommitted here":
        (worktrees.here / "app.txt").write_text("open", encoding="utf-8")

    notice = red_gate_planning_notice(worktrees.here)

    assert _asks_to_check_first(notice)
    assert ("but there are uncommitted changes here" in notice) == (doubt == "uncommitted here")


@pytest.mark.parametrize("passed_later", [True, False])
def test_of_two_results_for_the_same_state_the_newer_one_wins(
    worktrees: _Worktrees, passed_later: bool
) -> None:
    _red(worktrees.here, 1)
    _take_over(worktrees.there, worktrees.here)
    _gate(worktrees.there, _GREEN)
    note = _note_of(worktrees, _git(worktrees.there, "rev_parse", "HEAD"))
    passed = time.time() + (60 if passed_later else -60)
    os.utime(note, (passed, passed))

    notice = red_gate_planning_notice(worktrees.here)

    assert ("Plan the repair as an early unit" in notice) is not passed_later
    assert _only_tells_of_a_pass(notice, worktrees, "red 0") is passed_later
    assert ("failed (exit 1) on this same state (tree " in notice) is passed_later


def test_a_state_that_passes_once_more_has_passed_now(worktrees: _Worktrees) -> None:
    red = _red(worktrees.here, 1)
    _take_over(worktrees.there, worktrees.here)
    _gate(worktrees.there, _GREEN)
    os.utime(_note_of(worktrees, red), (time.time() - 3600,) * 2)
    assert "Plan the repair as an early unit" in red_gate_planning_notice(worktrees.here)

    publication_gate_record_path(worktrees.there).unlink()
    _gate(worktrees.there, _GREEN)

    assert _only_tells_of_a_pass(red_gate_planning_notice(worktrees.here), worktrees, "red 0")


def test_an_earlier_pass_of_this_worktree_is_not_called_another_one(
    worktrees: _Worktrees,
) -> None:
    _gate(worktrees.here, _GREEN)
    _commit(worktrees.here, "red")
    _gate(worktrees.here, _RED)
    _git(worktrees.here, "reset", "-q", "--hard", "HEAD~1")

    notice = red_gate_planning_notice(worktrees.here)

    assert "passed here on commit " in notice
    assert "another worktree" not in notice
    assert "not checked here" not in notice


def test_every_pass_elsewhere_brings_one_more_round_and_no_more(worktrees: _Worktrees) -> None:
    _red(worktrees.here, MAX_PUBLICATION_GATE_FAILURES)
    sent = []
    for number in range(3):
        passed = _pass_there(worktrees, f"repaired {number}")
        _take_over(worktrees.here, worktrees.there)
        _commit(worktrees.here, f"broken {number}")
        _gate(worktrees.here, _RED)
        sent.append(_sent_back(worktrees.here))
        assert f'{_ONE_MORE} {passed[:7]} "repaired {number}".' in sent[-1]
        for again in range(2):
            _commit(worktrees.here, f"still broken {number} {again}")
            _gate(worktrees.here, _RED)
            sent.append(_sent_back(worktrees.here))

    assert [bool(text) for text in sent] == [True, False, False] * 3


@pytest.mark.parametrize("doubt", ["old note", "older pass", "no ancestor", "green there"])
def test_a_pass_that_does_not_speak_for_this_code_brings_no_round(
    worktrees: _Worktrees, doubt: str
) -> None:
    _red(worktrees.here, MAX_PUBLICATION_GATE_FAILURES)
    passed = _pass_there(worktrees, "repaired")
    note = _note_of(worktrees, passed)
    if doubt == "old note":
        note.write_text("", encoding="utf-8")
    elif doubt == "older pass":
        os.utime(note, (time.time() - 3600,) * 2)
    if doubt != "no ancestor":
        _take_over(worktrees.here, worktrees.there)
    if doubt == "green there":
        assert not _gate(worktrees.here, _RED).passed
        assert _sent_back(worktrees.here) == ""
        _pass_there(worktrees, "repaired again")
        _take_over(worktrees.here, worktrees.there)
    _commit(worktrees.here, "broken")

    _gate(worktrees.here, _RED)

    assert _sent_back(worktrees.here) == ""


def test_a_clean_pass_stays_one_when_an_older_version_notes_it_again(
    worktrees: _Worktrees,
) -> None:
    _red(worktrees.here, 1)
    note = _note_of(worktrees, _pass_there(worktrees, "repaired"))
    note.touch()
    note.with_name("f" * 40).touch()
    _take_over(worktrees.here, worktrees.there)

    assert _only_tells_of_a_pass(red_gate_planning_notice(worktrees.here), worktrees, "repaired")
