from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.pipeline.gate_output import GATE_OUTPUT_PATH
from ralph.pipeline.publication_gate import (
    MAX_PUBLICATION_GATE_FAILURES,
    PublicationGateResult,
    PublicationGateRun,
    check_publication_gate,
    leave_publication_gate_feedback,
    publication_gate_feedback,
    publication_gate_record_path,
    red_gate_planning_notice,
)
from ralph.policy.loader import cached_default_policy_bundle

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_the_planner_still_hears_of_a_red_gate_whose_rounds_are_used_up": "the last assertion covers a red result of another tree while rounds are left; it was dropped without a word and is now told as not checked on the current state, with the request to check first and without a repair request",
}

_COMMAND = "make verify"
_PASS = (0, "3 passed\n")
_LANDINGS = 20


def _comment_findings(count: int) -> tuple[int, str]:
    findings = "".join(
        f"  tools/step.sh:{line}: comment found — delete the comment or encode it in code\n"
        for line in range(1, count + 1)
    )
    return (
        2,
        f"$ sh tools/check.sh audit-comments\n{findings}"
        "FAIL: gate failed with exit 1 (see docs/clean-code-policy.md § Commenting policy).\n"
        "make: *** [Makefile:51: audit-comments] Error 1\n",
    )


def _failed_tests(count: int) -> tuple[int, str]:
    names = "".join(f"FAILED tests/test_app.py::test_{n} - assert 0\n" for n in range(count))
    return 1, f"{names}{count} failed in 3.10s\n"


_COMMENTS_SHRINK = [_comment_findings(60 - landing) for landing in range(_LANDINGS)]
_TESTS_SHRINK = [_failed_tests(_LANDINGS - landing) for landing in range(_LANDINGS)]
_STEPS_ALTERNATE = [
    (2, f"make: *** [Makefile:{landing % 2 + 4}: {('lint', 'types')[landing % 2]}] Error 1\n")
    for landing in range(_LANDINGS)
]
_KINDS_ALTERNATE = [
    ((124, "building\n"), (1, "[verify] FAILED: lint\n"))[landing % 2]
    for landing in range(_LANDINGS)
]
_BACKLOGS = [
    pytest.param(_COMMENTS_SHRINK, id="comment-findings-shrink"),
    pytest.param(_TESTS_SHRINK, id="failed-tests-shrink"),
    pytest.param(_STEPS_ALTERNATE, id="two-steps-in-turn"),
    pytest.param(_KINDS_ALTERNATE, id="time-limits-and-failures-in-turn"),
]


@pytest.fixture
def warnings() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(lines.append, level="WARNING", format="{message}")
    yield lines
    logger.remove(sink)


def _land(
    root: Path, run: tuple[int, str], tree: int, command: str = _COMMAND
) -> PublicationGateResult:
    policy = root / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(f"RALPH-FACT: authoritative_verify_command: `{command}`\n", encoding="utf-8")
    exit_code, output = run
    result = check_publication_gate(
        root,
        "HEAD",
        runner=lambda *_: PublicationGateRun(exit_code, output, timed_out=exit_code == 124),
        tree_of=lambda *_: f"{tree:040x}",
        holds_tree=lambda *_: True,
    )
    assert result is not None
    return result


def _goes_back(root: Path) -> bool:
    policy = cached_default_policy_bundle().pipeline
    return publication_gate_feedback(root, policy, "development_commit") is not None


def _send_backs(root: Path, runs: list[tuple[int, str]], first_tree: int = 1) -> list[bool]:
    sent = []
    for tree, run in enumerate(runs, first_tree):
        _land(root, run, tree)
        sent.append(_goes_back(root))
    return sent


def _record(root: Path) -> dict[str, object]:
    raw: dict[str, object] = json.loads(
        publication_gate_record_path(root).read_text(encoding="utf-8")
    )
    return raw


def _write_record(root: Path, **fields: object) -> None:
    path = publication_gate_record_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "command": _COMMAND,
        "tree_sha": "e" * 40,
        "exit_code": 1,
        "timed_out": False,
        "output_tail": "[verify] FAILED: lint\n",
        **fields,
    }
    path.write_text(json.dumps(record), encoding="utf-8")


def _notice(root: Path) -> str:
    return red_gate_planning_notice(root, tree_of=lambda *_: "f" * 40)


@pytest.mark.parametrize("runs", _BACKLOGS)
def test_a_command_that_never_passed_sends_nothing_back(
    tmp_path: Path, runs: list[tuple[int, str]]
) -> None:
    assert _send_backs(tmp_path, runs) == [False] * _LANDINGS
    assert not leave_publication_gate_feedback(tmp_path, cached_default_policy_bundle().pipeline)


@pytest.mark.parametrize("runs", _BACKLOGS)
def test_after_a_pass_there_are_five_send_backs_until_the_next_pass(
    tmp_path: Path, runs: list[tuple[int, str]]
) -> None:
    expected = [True] * MAX_PUBLICATION_GATE_FAILURES
    expected += [False] * (_LANDINGS - MAX_PUBLICATION_GATE_FAILURES)
    _land(tmp_path, _PASS, 100)

    assert _send_backs(tmp_path, runs) == expected

    _land(tmp_path, _PASS, 101)
    assert _send_backs(tmp_path, runs, 200) == expected


def test_the_planner_hears_what_an_old_backlog_means_on_every_tree(tmp_path: Path) -> None:
    _land(tmp_path, _comment_findings(1055), 1)

    notice = _notice(tmp_path)

    assert "THE VERIFY COMMAND HAS NOT PASSED HERE YET" in notice
    assert "sends none of them back to development, new ones included" in notice
    assert "- failed step: audit-comments" in notice
    assert f"Complete output: `{GATE_OUTPUT_PATH}`" in notice
    assert "plan no mass clean-up unless the request asks for it" in notice
    assert "the repair of what this run's own work caused" in notice
    assert "nothing is blocked" in notice
    assert "early unit" not in notice
    assert "comment found" not in notice

    _land(tmp_path, _PASS, 2)
    assert _notice(tmp_path) == ""


@pytest.mark.parametrize(
    ("last", "said"),
    [
        pytest.param((-15, "killed\n"), "ended without a result (exit -15)", id="killed"),
        pytest.param(
            (3, "Verification deadline exhausted (525s)\n"),
            "ended without a result (exit 3)",
            id="own-deadline",
        ),
        pytest.param((124, "building\n"), "timed out (exit 124)", id="time-limit"),
        pytest.param(
            (127, "/bin/sh: 1: make: not found\n"), "make: not found", id="invocation-error"
        ),
    ],
)
def test_the_notice_outlasts_a_run_that_shows_no_failed_check(
    tmp_path: Path, last: tuple[int, str], said: str
) -> None:
    _land(tmp_path, last, 1)
    assert "audit-comments" not in _notice(tmp_path)
    _land(tmp_path, _comment_findings(3), 2)
    for tree in (3, 4):
        _land(tmp_path, last, tree)

        notice = _notice(tmp_path)

        assert said in notice
        assert "- failed step: audit-comments" in notice
        assert "plan no mass clean-up unless the request asks for it" in notice
        assert not _goes_back(tmp_path)

    _land(tmp_path, (2, "make: *** [Makefile:4: lint] Error 1\n"), 5)
    _land(tmp_path, last, 6)
    assert "- failed step: lint" in _notice(tmp_path)
    assert "audit-comments" not in _notice(tmp_path)

    _land(tmp_path, last, 7, "make check")
    assert "failed step" not in _notice(tmp_path)

    _land(tmp_path, _comment_findings(3), 8, "make check")
    _land(tmp_path, _PASS, 9, "make check")
    _land(tmp_path, last, 10, "make check")
    assert "failed step" not in _notice(tmp_path)


def test_the_notice_outlasts_a_kill_even_when_the_red_run_named_nothing(tmp_path: Path) -> None:
    _land(tmp_path, (1, "quiet work\n"), 1)
    _land(tmp_path, (-15, "killed\n"), 2)

    assert "HAS NOT PASSED HERE YET" in _notice(tmp_path)


def test_the_planner_still_hears_of_a_red_gate_whose_rounds_are_used_up(tmp_path: Path) -> None:
    _land(tmp_path, _PASS, 100)
    _send_backs(tmp_path, _TESTS_SHRINK[:MAX_PUBLICATION_GATE_FAILURES])
    assert _notice(tmp_path) != ""

    _land(tmp_path, _PASS, 101)
    _send_backs(tmp_path, _TESTS_SHRINK[:1])
    notice = _notice(tmp_path)
    assert "## THE VERIFY COMMAND WAS RED ON ANOTHER STATE" in notice
    assert f"no longer in the history (tree {'0' * 12})" in notice
    assert "It was not checked on the current state. " in notice
    assert "Check first: run the steps named here once on their own" in notice
    assert "Plan the repair as an early unit" not in notice


def test_one_warning_says_why_nothing_is_sent_back(tmp_path: Path, warnings: list[str]) -> None:
    _land(tmp_path, _comment_findings(3), 1)

    assert len(warnings) == 1
    assert len(warnings[0].splitlines()) == 1
    assert "the commits land and its failure is not sent back to development" in warnings[0]
    assert "has not passed in this checkout yet" in warnings[0]
    assert "round" not in warnings[0]


@pytest.mark.parametrize("between", [(-15, "killed\n"), (3, "Verification deadline exhausted\n")])
def test_a_run_without_a_verdict_changes_neither_rule(
    tmp_path: Path, between: tuple[int, str]
) -> None:
    _land(tmp_path, between, 1)
    _land(tmp_path, _failed_tests(1), 2)
    assert not _goes_back(tmp_path)

    _land(tmp_path, _PASS, 3)
    assert _send_backs(tmp_path, _TESTS_SHRINK[:3], 4) == [True] * 3
    _land(tmp_path, between, 7)
    assert _send_backs(tmp_path, _TESTS_SHRINK[:3], 8) == [True, True, False]


@pytest.mark.parametrize(
    ("counts", "left"),
    [
        ({"route_backs": 1, "pass_seconds": 93.8, "pass_command": _COMMAND}, 4),
        ({"route_backs": 0, "time_rounds": 5}, 0),
        ({"route_backs": 2, "time_rounds": 1}, 2),
    ],
)
def test_a_record_of_an_older_version_counts_as_unknown_and_keeps_its_rounds(
    tmp_path: Path, counts: dict[str, object], left: int
) -> None:
    _write_record(tmp_path, **counts)

    assert _send_backs(tmp_path, _TESTS_SHRINK[:6]) == [True] * left + [False] * (6 - left)


def test_a_red_run_of_the_previous_build_does_not_hide_an_earlier_pass(tmp_path: Path) -> None:
    _write_record(tmp_path, pass_command="", pass_seconds=93.8, route_backs=1, time_rounds=0)

    assert _send_backs(tmp_path, _TESTS_SHRINK[:5]) == [True] * 4 + [False]


def test_an_empty_pass_command_without_a_pass_time_means_never_passed(tmp_path: Path) -> None:
    _write_record(tmp_path, pass_command="", pass_seconds=0.0)

    assert _send_backs(tmp_path, _TESTS_SHRINK[:1]) == [False]


def test_a_repaired_declaration_starts_as_never_passed(tmp_path: Path) -> None:
    _write_record(
        tmp_path,
        command="make verify (runs the checks)",
        exit_code=2,
        invocation_error="the declared command is not runnable",
    )

    assert _land(tmp_path, _comment_findings(3), 1).never_passed
    assert not _goes_back(tmp_path)


def test_another_command_starts_again_as_never_passed(tmp_path: Path) -> None:
    _land(tmp_path, _PASS, 1)
    assert _send_backs(tmp_path, _TESTS_SHRINK[:2], 2) == [True] * 2

    result = _land(tmp_path, _failed_tests(1), 10, "make check")

    assert (result.never_passed, result.route_backs) == (True, 0)
    assert not _goes_back(tmp_path)

    assert _land(tmp_path, _failed_tests(1), 11).never_passed
    assert not _goes_back(tmp_path)


def test_the_state_is_in_the_record_that_a_restarted_run_reads(tmp_path: Path) -> None:
    _land(tmp_path, _failed_tests(2), 1)
    assert _record(tmp_path)["pass_command"] == ""

    _land(tmp_path, _PASS, 2)
    _send_backs(tmp_path, _TESTS_SHRINK[:2], 3)
    record = _record(tmp_path)
    assert (record["pass_command"], record["route_backs"]) == (_COMMAND, 2)
