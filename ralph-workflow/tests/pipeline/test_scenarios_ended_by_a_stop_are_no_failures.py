from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from ralph.pipeline.publication_gate import (
    PublicationGateResult,
    PublicationGateRun,
    check_publication_gate,
    last_publication_gate_result,
    publication_gate_record_path,
    red_gate_planning_notice,
)

if TYPE_CHECKING:
    from pathlib import Path

_STOP = "      SIGTERM (SignalException)\n"
_WRONG = "      expected true, got false (RuntimeError)\n"
_AFTER_THE_STOP = (
    '      Failed to open TCP connection (Connection refused - connect(2) for "localhost" port 1) '
    "(Errno::ECONNREFUSED)\n"
    "      ./features/steps/hooks.rb:6:in 'block in <main>'\n"
)
_LISTED = "cucumber features/list.feature:{line} # Scenario: The list opens\n"
_LIMIT = "TIMEOUT: lane (b) exceeded 55.0s limit.\n"
_STEP_ENDS = "FAILED: gate exited 124.\n❌ Scenarios failed in 56.5s\n"


def _scenario(line: int, error: str = _STOP, later: str = _AFTER_THE_STOP) -> str:
    return (
        "  @browser\n"
        f"  Scenario: The list opens # features/list.feature:{line}\n"
        "    Given a reader with no lists # features/steps/list.rb:19\n"
        f"{error}"
        "      ./features/steps/list.rb:23:in `a reader with no lists'\n"
        "    When the reader opens the list # features/steps/list.rb:37\n"
        "    Then the list is empty # features/steps/list.rb:40\n"
        f"{later}\n"
    )


def _counts(
    scenarios: str = "7 scenarios (1 failed, 6 passed)",
    steps: str = "39 steps (1 failed, 2 skipped, 36 passed)",
    listed: str = _LISTED.format(line=11),
) -> str:
    return f"Failing Scenarios:\n{listed}\n{scenarios}\n{steps}\n0m49.8s\n"


_KILLED_LANE = f"Feature: Lists\n\n{_scenario(11)}{_counts()}"


def _check(root: Path, output: str) -> PublicationGateResult:
    policy = root / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text("RALPH-FACT: authoritative_verify_command: `bin/ci`\n", encoding="utf-8")
    result = check_publication_gate(
        root,
        "HEAD",
        runner=lambda *_: PublicationGateRun(1, output, elapsed_seconds=84.5),
        tree_of=lambda *_: "a" * 40,
    )
    assert result is not None
    return result


def test_scenarios_ended_by_the_stop_of_a_time_limit_are_no_failures(tmp_path: Path) -> None:
    result = _check(tmp_path, f"{_KILLED_LANE}{_LIMIT}{_KILLED_LANE}{_LIMIT}{_STEP_ENDS}")

    assert result.only_time_failed
    assert result.steps_cut_off == ("Scenarios (56 s)",)


def test_the_record_and_the_notices_say_how_many_there_were(tmp_path: Path) -> None:
    result = _check(tmp_path, f"{_KILLED_LANE}{_LIMIT}{_KILLED_LANE}{_LIMIT}{_STEP_ENDS}")
    record = json.loads(publication_gate_record_path(tmp_path).read_text(encoding="utf-8"))
    loaded = last_publication_gate_result(tmp_path)

    assert record["scenarios_ended_by_the_stop"] == 2
    assert loaded is not None and loaded.scenarios_ended_by_the_stop == 2
    said = "2 scenarios counted as failed were ended by a stop signal"
    assert said in result.feedback()
    assert said in red_gate_planning_notice(tmp_path, tree_of=lambda *_: "a" * 40)


def test_one_lane_with_several_ended_scenarios_is_counted_as_a_whole(tmp_path: Path) -> None:
    listed = f"{_LISTED.format(line=11)}{_LISTED.format(line=29)}"
    counts = _counts("7 scenarios (2 failed, 5 passed)", "39 steps (2 failed, 37 passed)", listed)

    result = _check(tmp_path, f"{_scenario(11)}{_scenario(29)}{counts}{_LIMIT}{_STEP_ENDS}")

    assert result.only_time_failed
    assert result.scenarios_ended_by_the_stop == 2


@pytest.mark.parametrize(
    "lane",
    [
        pytest.param(f"{_scenario(11, _WRONG)}{_counts()}", id="an-error-of-its-own"),
        pytest.param(f"{_scenario(11, _WRONG + _STOP)}{_counts()}", id="an-error-before-the-stop"),
        pytest.param(
            f"{_scenario(11, '', _WRONG)}{_scenario(29)}{_counts()}", id="another-scenario"
        ),
        pytest.param(
            _scenario(11).replace("    Given", f"{_WRONG}    Given", 1) + _counts(),
            id="an-error-before-the-first-step",
        ),
        pytest.param(
            f"{_scenario(11)}{_counts('7 scenarios (2 failed, 5 passed)')}", id="more-scenarios"
        ),
        pytest.param(
            f"{_scenario(11)}{_counts(steps='39 steps (2 failed, 37 passed)')}", id="more-steps"
        ),
        pytest.param(
            f"{_scenario(11)}{_counts(listed=_LISTED.format(line=11) * 2)}", id="more-listed"
        ),
        pytest.param(f"{_scenario(11)}{_counts(listed='')}", id="none-listed"),
        pytest.param(f"{_scenario(11)}{_counts('7 scenarios (1 failed')}", id="unreadable-count"),
        pytest.param(
            f"{_scenario(11)}{_counts(steps='39 steps (1 failed, 1 undefined, 37 passed)')}",
            id="an-undefined-step",
        ),
        pytest.param(_scenario(11), id="no-counts"),
        pytest.param(f"{_KILLED_LANE}{_scenario(29, _WRONG)}{_counts()}", id="the-next-lane"),
        pytest.param(f"{_KILLED_LANE}AssertionError: 1 != 2\n", id="an-error-outside"),
    ],
)
def test_a_failure_beside_the_stop_stays_a_real_failure(tmp_path: Path, lane: str) -> None:
    result = _check(tmp_path, f"{lane}{_LIMIT}{_STEP_ENDS}")

    assert not result.only_time_failed
    assert result.scenarios_ended_by_the_stop == 0
    assert "ended by a stop signal" not in result.feedback()


_FAILED_IN_A_ROW_OF_EXAMPLES = (
    "  Scenario Outline: The list opens # features/list.feature:29\n"
    "    Given a reader with <count> lists # features/list.feature:30\n\n"
    "    Examples: \n"
    "      | count |\n"
    "      | 2     |\n"
    "      the list had 2 entries (Spec::Mismatch)\n\n"
)


@pytest.mark.parametrize("between", [_LIMIT, ""], ids=["limit-named", "limit-not-named"])
@pytest.mark.parametrize("next_lane", [_FAILED_IN_A_ROW_OF_EXAMPLES, ""], ids=["rows", "dots"])
def test_a_lane_without_counts_explains_nothing_in_the_next_one(
    tmp_path: Path, between: str, next_lane: str
) -> None:
    counts = _counts(listed=_LISTED.format(line=29))

    result = _check(tmp_path, f"{_scenario(11)}{between}{next_lane}{counts}{_LIMIT}{_STEP_ENDS}")

    assert not result.only_time_failed
    assert result.scenarios_ended_by_the_stop == 0


@pytest.mark.parametrize(
    "between",
    [
        pytest.param(_LIMIT, id="its-limit-was-named"),
        pytest.param("timed out after 55s\n❌ Scenarios failed in 55.9s\n", id="its-step-ended"),
        pytest.param(_FAILED_IN_A_ROW_OF_EXAMPLES.replace(":29", ":11"), id="it-ran-again"),
    ],
)
def test_a_repeated_lane_is_not_explained_by_the_first_one(tmp_path: Path, between: str) -> None:
    result = _check(tmp_path, f"{_scenario(11)}{between}{_counts()}{_LIMIT}{_STEP_ENDS}")

    assert not result.only_time_failed
    assert result.scenarios_ended_by_the_stop == 0


@pytest.mark.parametrize(
    "listed",
    [
        "cucumber /work/features/list.feature:11 # Scenario: The list opens\n",
        "cucumber features/list.feature:11 # Scenario: The list opens\n",
    ],
)
def test_the_listed_place_may_hold_the_whole_path(tmp_path: Path, listed: str) -> None:
    result = _check(tmp_path, f"{_scenario(11)}{_counts(listed=listed)}{_LIMIT}{_STEP_ENDS}")

    assert result.only_time_failed


@pytest.mark.parametrize("place", ["features/list.feature:29", "myfeatures/list.feature:11"])
def test_a_listed_scenario_that_was_not_ended_is_a_failure(tmp_path: Path, place: str) -> None:
    counts = _counts(listed=f"cucumber {place} # Scenario: The list opens\n")

    result = _check(tmp_path, f"{_scenario(11)}{counts}{_LIMIT}{_STEP_ENDS}")

    assert not result.only_time_failed


def test_without_a_time_limit_the_stop_explains_nothing(tmp_path: Path) -> None:
    result = _check(tmp_path, f"{_KILLED_LANE}❌ Scenarios failed in 56.5s\n")

    assert not result.only_time_failed
    assert result.scenarios_ended_by_the_stop == 0
