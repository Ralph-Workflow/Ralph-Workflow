from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from ralph.pipeline.publication_gate import (
    MAX_INCONCLUSIVE_GATE_RUNS,
    MAX_PUBLICATION_GATE_FAILURES,
    PublicationGateResult,
    PublicationGateRun,
    check_publication_gate,
    last_publication_gate_result,
    publication_gate_feedback,
    publication_gate_record_path,
    red_gate_planning_notice,
)
from ralph.policy.loader import cached_default_policy_bundle

if TYPE_CHECKING:
    from pathlib import Path

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_development_gets_the_facts_and_repeats_the_command_first": (
        "the notice told development to repeat the whole command first, while the prompt forbids "
        "exactly that; it now gives the prompt's own rule, so the test carries a new name and "
        "expects that rule and what follows when the steps pass alone but not together"
    ),
}

_BUDGET = "test budget exhausted — wall clock exceeded\n"
_CANCELLED = "[verify] CANCELLED\n"
_LINT = "✅ Lint passed in 9.00s\n"
_LINT_AND_TYPES = f"{_LINT}✅ Types passed in 9.00s\n"
_GREEN = f"{_LINT_AND_TYPES}✅ Tests passed in 9.00s\n"
_LIMIT = "TIMEOUT: lane 1 exceeded 55.0s limit.\n"
_TESTS_CUT_OFF = f"{_LIMIT}❌ Tests failed in 55.70s\n"
_SLOW = "## THE VERIFY COMMAND IS TOO SLOW"
_UNPROVEN = "## THE RESULT OF THE VERIFY COMMAND IS UNPROVEN"
_RED = "## THE VERIFY COMMAND IS RED"


class _Landings:
    def __init__(self, root: Path, passed: str = _GREEN) -> None:
        self.root = root
        self.trees = 0
        policy = root / "docs" / "ralph-workflow-policy" / "verification-policy.md"
        policy.parent.mkdir(parents=True)
        policy.write_text(
            "RALPH-FACT: authoritative_verify_command: `make verify`\n", encoding="utf-8"
        )
        assert not self.land(0, passed)

    def land(self, exit_code: int, output: str, *, same_tree: bool = False) -> bool:
        self.trees += 0 if same_tree else 1
        run = PublicationGateRun(
            exit_code,
            output,
            timed_out=exit_code == 124,
            elapsed_seconds=60.0,
            cpu_pressure_percent=41.0,
        )
        check_publication_gate(
            self.root, "HEAD", runner=lambda *_: run, tree_of=lambda *_: f"{self.trees:040x}"
        )
        policy = cached_default_policy_bundle().pipeline
        return publication_gate_feedback(self.root, policy, "development_commit") is not None

    def record(self) -> PublicationGateResult:
        result = last_publication_gate_result(self.root)
        assert result is not None
        return result

    def told_to_planning(self) -> str:
        notice = red_gate_planning_notice(self.root, tree_of=lambda *_: f"{self.trees:040x}")
        return notice.partition("\n")[0]


@pytest.mark.parametrize(
    "output",
    [
        pytest.param(f"{_LINT_AND_TYPES}{_BUDGET}", id="nothing-but-the-budget-line"),
        pytest.param(
            f"{_LINT_AND_TYPES}1 failed, 20 passed in 3.20s\n{_BUDGET}", id="a-test-summary"
        ),
        pytest.param(
            f"{_GREEN}slow test measured 120ms at or above 100ms\ncoverage of 80% not met: 71%\n",
            id="a-failure-after-every-step-passed",
        ),
        pytest.param(
            f"{_LINT_AND_TYPES}FAILED tests/a.py::b - assert 'budget exhausted' in ''\n",
            id="a-failure-that-names-the-marker",
        ),
        pytest.param(
            f"{_LINT_AND_TYPES}✕ rejects a call when deadline exceeded (3 ms)\n",
            id="a-failed-test-named-after-the-marker",
        ),
        pytest.param(
            f"{_LINT}src/a.py:3:1: E501\n✅ Types passed in 9.00s\n{_BUDGET}",
            id="a-finding-before-the-result-of-another-step",
        ),
        pytest.param(
            f"{_LINT_AND_TYPES}tests/test_a.py ..F....   [ 10%]\n{_BUDGET}",
            id="a-failed-test-in-a-progress-row",
        ),
        pytest.param(
            f"{_LINT_AND_TYPES}[gw0] ....F...\n{_BUDGET}", id="a-failed-test-in-a-worker-row"
        ),
        pytest.param(f"{_LINT_AND_TYPES}E       assert 1 == 2\n{_BUDGET}", id="a-bare-assertion"),
        pytest.param(f"{_LINT_AND_TYPES}{_TESTS_CUT_OFF}", id="a-step-cut-off-at-its-limit"),
        pytest.param(f"❌ lint failed in 3s\n{_CANCELLED}", id="a-failed-step-then-cancelled"),
        pytest.param(f"lint failed\n{_CANCELLED}", id="a-failure-in-words-then-cancelled"),
        pytest.param(
            f"make: *** [Makefile:3: lint] Error 1\n{_CANCELLED}", id="a-failed-target-cancelled"
        ),
    ],
)
def test_no_text_clears_a_red_run(tmp_path: Path, output: str) -> None:
    landings = _Landings(tmp_path)

    assert landings.land(1, output)
    assert not landings.record().passed


@pytest.mark.parametrize("exit_code", [-4, -6, -7, -8, -11])
def test_a_crash_is_no_interruption(tmp_path: Path, exit_code: int) -> None:
    assert _Landings(tmp_path).land(exit_code, "building\n")


def test_a_failure_in_the_output_of_a_stopped_run_goes_back_at_once(tmp_path: Path) -> None:
    assert _Landings(tmp_path).land(-15, f"lint failed\n{'still running\n' * 5000}")


@pytest.mark.parametrize(("exit_code", "output"), [(-9, "building\n"), (2, _CANCELLED)])
def test_a_run_interrupted_after_every_landing_goes_back(
    tmp_path: Path, exit_code: int, output: str
) -> None:
    landings = _Landings(tmp_path)

    sent_back = [landings.land(exit_code, output) for _ in range(MAX_INCONCLUSIVE_GATE_RUNS)]

    assert sent_back == [False] * (MAX_INCONCLUSIVE_GATE_RUNS - 1) + [True]
    assert landings.told_to_planning() == _UNPROVEN


def test_a_result_starts_the_count_of_interruptions_again(tmp_path: Path) -> None:
    landings = _Landings(tmp_path)
    for _ in range(MAX_INCONCLUSIVE_GATE_RUNS - 1):
        assert not landings.land(-15, "building\n")
    assert landings.land(1, "❌ Lint failed in 3.00s\n")

    assert not landings.land(-15, "building\n")


def test_a_run_that_is_always_out_of_time_goes_back_five_times(tmp_path: Path) -> None:
    landings = _Landings(tmp_path)

    sent_back = [landings.land(2, _BUDGET) for _ in range(MAX_PUBLICATION_GATE_FAILURES + 2)]

    assert sent_back == [True] * MAX_PUBLICATION_GATE_FAILURES + [False, False]


@pytest.mark.parametrize("told", [_BUDGET, f"{_LINT_AND_TYPES}{_TESTS_CUT_OFF}"])
def test_a_repeat_that_passes_on_the_same_tree_clears_the_result(tmp_path: Path, told: str) -> None:
    landings = _Landings(tmp_path)
    assert landings.land(1, told)

    assert not landings.land(0, _GREEN, same_tree=True)

    assert landings.record().passed
    assert landings.record().route_backs == 0
    assert landings.told_to_planning() == ""


def test_repeats_on_the_same_tree_use_the_same_five_rounds(tmp_path: Path) -> None:
    landings = _Landings(tmp_path)

    sent_back = [
        landings.land(2, _BUDGET, same_tree=nth > 0)
        for nth in range(MAX_PUBLICATION_GATE_FAILURES + 2)
    ]

    assert sent_back == [True] * MAX_PUBLICATION_GATE_FAILURES + [False, False]


def test_a_known_failure_is_not_repeated_on_the_same_tree(tmp_path: Path) -> None:
    landings = _Landings(tmp_path)
    assert landings.land(1, "❌ Lint failed in 3.00s\n")

    landings.land(0, _GREEN, same_tree=True)

    assert not landings.record().passed


def test_a_result_that_awaits_its_repeat_uses_up_no_round(tmp_path: Path) -> None:
    landings = _Landings(tmp_path)
    assert landings.land(2, _BUDGET)
    policy = cached_default_policy_bundle().pipeline

    assert publication_gate_feedback(tmp_path, policy, "development_commit") is None

    assert landings.record().route_backs == 1
    assert landings.told_to_planning() == _UNPROVEN


def test_planning_is_not_told_of_an_awaited_result_of_another_tree(tmp_path: Path) -> None:
    landings = _Landings(tmp_path)
    assert landings.land(2, _BUDGET)
    assert landings.told_to_planning() == _UNPROVEN

    landings.trees += 1

    assert landings.told_to_planning() == ""


def test_an_interrupted_repeat_is_repeated_again(tmp_path: Path) -> None:
    landings = _Landings(tmp_path)
    assert landings.land(2, _BUDGET)

    assert not landings.land(-15, "building\n", same_tree=True)

    assert landings.record().awaits_repeat
    assert not landings.land(0, _GREEN, same_tree=True)
    assert landings.record().passed


def test_a_slow_run_after_a_failure_still_names_that_failure_to_planning(tmp_path: Path) -> None:
    landings = _Landings(tmp_path)
    landings.land(1, "❌ Lint failed in 3.00s\n")
    landings.land(1, f"{_LINT_AND_TYPES}{_TESTS_CUT_OFF}")

    notice = red_gate_planning_notice(tmp_path, tree_of=lambda *_: f"{landings.trees:040x}")

    assert notice.startswith(_SLOW)
    assert "The last run that showed failed checks named:\n- failed step: Lint" in notice


def test_an_older_record_that_was_cleared_on_time_reads_as_unproven(tmp_path: Path) -> None:
    landings = _Landings(tmp_path)
    landings.land(2, _BUDGET)
    path = publication_gate_record_path(tmp_path)
    record = json.loads(path.read_text(encoding="utf-8"))
    for field in ("unproven", "steps_passed", "steps_cut_off", "told_development"):
        del record[field]
    path.write_text(json.dumps({**record, "time_only": True}), encoding="utf-8")

    assert landings.record().routes_back_to_development
    assert "Fix the failures below" not in landings.record().feedback()
    assert landings.told_to_planning() == _UNPROVEN


@pytest.mark.parametrize(
    ("exit_code", "output", "heading"),
    [
        pytest.param(1, f"{_LINT_AND_TYPES}{_TESTS_CUT_OFF}", _SLOW, id="cut-off-at-its-limit"),
        pytest.param(
            1,
            f"✅ Types passed in 9.00s\n{_TESTS_CUT_OFF}{_LINT}",
            _SLOW,
            id="the-order-of-the-steps-does-not-matter",
        ),
        pytest.param(124, _LINT, _SLOW, id="the-command-hit-its-own-limit"),
        pytest.param(1, f"{_LINT}{_TESTS_CUT_OFF}", _UNPROVEN, id="a-step-is-missing"),
        pytest.param(1, _GREEN, _UNPROVEN, id="every-step-passed"),
        pytest.param(1, f"{_LINT}{_BUDGET}", _UNPROVEN, id="only-a-budget-line"),
        pytest.param(
            2,
            f"{_LINT}{_BUDGET}make: *** [Makefile:3: verify] Error 2\n",
            _UNPROVEN,
            id="the-closing-line-of-the-whole-command",
        ),
        pytest.param(
            2, f"make: *** [Makefile:3: lint] Error 1\n{_BUDGET}", _RED, id="another-target-failed"
        ),
        pytest.param(1, "❌ Lint failed in 3.00s\n", _RED, id="a-failed-step"),
        pytest.param(
            1,
            f"{_LINT}2 failed, 9 passed in 3.20s\n{_TESTS_CUT_OFF}",
            _RED,
            id="failed-tests-beside-a-limit",
        ),
    ],
)
def test_the_wording_says_only_what_was_seen(
    tmp_path: Path, exit_code: int, output: str, heading: str
) -> None:
    landings = _Landings(tmp_path)

    assert landings.land(exit_code, output)
    assert landings.told_to_planning() == heading


def test_development_gets_the_facts_and_runs_each_cut_off_step_alone(tmp_path: Path) -> None:
    landings = _Landings(tmp_path)
    landings.land(1, f"{_LINT_AND_TYPES}{_TESTS_CUT_OFF}")

    feedback = landings.record().feedback()

    assert "no other failure was seen" in feedback
    assert "a check that was cut off may still hold one" in feedback
    assert "Steps that passed: Lint, Types." in feedback
    assert "Steps cut off at their limit: Tests (56 s)." in feedback
    assert "The last pass took 60 s." in feedback
    assert "CPU pressure during this run: 41%" in feedback
    assert "run each step that was cut off once on its own" in feedback
    assert "If they pass alone but not together, find out what they compete for" in feedback
    assert "do not raise a limit" in feedback
