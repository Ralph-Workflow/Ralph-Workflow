from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.pipeline.gate_time_limit import failed_on_time_only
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
from tests._gate_passed_before import gate_passed_before

if TYPE_CHECKING:
    from pathlib import Path

_EXPLAINED = (
    "Enforcement mechanism: script/run_with_timeout.py starts the command in its own session and, "
    "at the wall-clock cap, terminates the whole process group with SIGTERM and then SIGKILL.\n"
    "Requirement: a slow or hung gate is a DEFECT to diagnose and optimize, never a budget to "
    "raise.\nFix the gate that owns this step. Diagnostic contract: gate-script-policy.md § "
    "Failure output.\n"
)
_CLOSING = (
    "FAILED: gate exited 1. Fix the underlying violation per verification-policy.md § "
    "Verification.\nGate duration: 119.12s (exit 1)\n"
)
_RUBOCOP = (
    1,
    "✅ Setup passed in 19.41s\n\nTypes: Python\n0 errors, 0 warnings, 0 informations\n"
    "✅ Types: Python passed in 44.66s\n\nStyle: Ruby\n$ bin/rubocop\n"
    f"TIMEOUT: command exceeded 60.0s limit (60.24s elapsed).\n{_EXPLAINED}"
    "❌ Style: Ruby failed in 60.32s\n\nTest: Cucumber\n15 scenarios (15 passed)\n"
    "Gate duration: 40.62s (exit 0)\n✅ Test: Cucumber passed in 40.71s\n\nTest: Python\n"
    "........................................................................ [ 72%]\n"
    "99 passed in 6.27s\n✅ Test: Python passed in 42.34s\n\nTest: RSpec\n"
    "102 examples, 0 failures\n✅ Test: RSpec passed in 52.25s\n\n"
    f"CI failed in 118.15s\n{_CLOSING}",
)
_RSPEC = (
    1,
    "✅ Test: Python passed in 55.84s\n\nTest: RSpec\n"
    "..........................................TIMEOUT: command exceeded 60.0s limit "
    f"(60.33s elapsed).\n{_EXPLAINED}❌ Test: RSpec failed in 60.65s\n\nCI failed in 91.05s\n"
    f"{_CLOSING}",
)
_WHOLE_RUN = (
    124,
    "✅ Test: Python passed in 55.84s\n"
    f"TIMEOUT: command exceeded 60.0s limit (60.21s elapsed).\n{_EXPLAINED}"
    "❌ Test: Cucumber failed in 60.43s\n"
    "#<Thread:0x00007f0d5b512fd8 open3.rb:917 run> terminated with exception "
    "(report_on_exception is true):\n"
    "open3.rb:917:in 'IO#read': stream closed in another thread (IOError)\n"
    f"TIMEOUT: command exceeded 120.0s limit (120.08s elapsed).\n{_EXPLAINED}",
)
_SLOW_RUNS = [_RUBOCOP, _RSPEC, _WHOLE_RUN]
RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_development_hears_that_only_time_failed": (
        "operator decision: the wording states only what was seen, so development now reads "
        "'It is too slow: no other failure was seen'; the check asks for that new text"
    ),
    "test_real_failures_in_between_do_not_prolong_the_rounds_for_time": (
        "replaced by test_time_limits_and_real_failures_share_the_rounds: time limits no "
        "longer have rounds of their own; every failure until the next pass shares five"
    ),
    "test_time_failures_in_between_do_not_prolong_the_rounds_of_a_real_failure": (
        "replaced by test_time_limits_and_real_failures_share_the_rounds: time limits no "
        "longer have rounds of their own; every failure until the next pass shares five"
    ),
    "test_only_a_pass_starts_the_count_again": (
        "the record keeps one count, route_backs, for time limits and real failures together"
    ),
}

_LINT_FAILED = (1, "[verify] FAILED: lint\napp.py:3: error: bad type\n")


def _check(root: Path, run: tuple[int, str], tree: int = 1) -> PublicationGateResult:
    if not publication_gate_record_path(root).exists():
        _declare(root)
        gate_passed_before(root)
    return _check_without_a_pass(root, run, tree)


def _declare(root: Path) -> None:
    policy = root / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text("RALPH-FACT: authoritative_verify_command: `bin/ci`\n", encoding="utf-8")


def _check_without_a_pass(root: Path, run: tuple[int, str], tree: int) -> PublicationGateResult:
    exit_code, output = run
    result = check_publication_gate(
        root,
        "HEAD",
        runner=lambda *_: PublicationGateRun(
            exit_code, output, timed_out=exit_code == 124, elapsed_seconds=119.0
        ),
        tree_of=lambda *_: f"{tree:040x}",
    )
    assert result is not None
    return result


def _goes_back(root: Path) -> bool:
    policy = cached_default_policy_bundle().pipeline
    return publication_gate_feedback(root, policy, "development_commit") is not None


@pytest.mark.parametrize(
    "run",
    [
        *_SLOW_RUNS,
        (124, "building\n"),
        (2, "unit tests: ok\nmake: *** [Makefile:4: verify] Error 124\n"),
        (1, "integration tests timed out after 5 minutes\nThe build failed.\n"),
        (1, "Command exceeded the time limit of 90 seconds\njob exited with code 1\n"),
        (1, "unit (12 tests) passed in 3s\nThe limit of 1500 ms was exceeded\n"),
    ],
)
def test_a_time_limit_alone_is_no_wrong_result(tmp_path: Path, run: tuple[int, str]) -> None:
    result = _check(tmp_path, run)

    assert result.only_time_failed
    assert not result.passed
    assert result.block is not None
    assert result.routes_back_to_development


@pytest.mark.parametrize(
    "run",
    [
        pytest.param(
            (1, "FAILED tests/test_timeout.py::test_timeout - assert 3 == 4\n1 failed in 2s\n"),
            id="a-test-called-timeout",
        ),
        pytest.param(
            (1, "FAILED tests/test_http.py::test_slow - timed out after 5 s, expected 200\n"),
            id="a-failed-test-that-speaks-of-a-limit",
        ),
        pytest.param((1, "✗ timeout exceeded 5 s limit is reported (12 ms)\n"), id="a-marked-test"),
        pytest.param(
            (1, _RUBOCOP[1].replace("102 examples, 0 failures", "102 examples, 1 failure")),
            id="one-limit-and-one-failed-test",
        ),
        pytest.param(
            (124, "12 examples, 2 failures\ntimed out after 60s\n"),
            id="failed-tests-and-then-the-limit",
        ),
        pytest.param(
            (
                1,
                "Types\n❌ Types failed in 3.10s\nTests\n"
                "TIMEOUT: command exceeded 60.0s limit (60.2s elapsed).\n"
                "❌ Tests failed in 60.30s\nCI failed in 64s\n",
            ),
            id="another-step-failed-without-a-limit",
        ),
        pytest.param(
            (
                1,
                "retry: TIMEOUT: command exceeded 60.0s limit (60.2s elapsed).\n"
                "❌ Types failed in 3.10s\nCI failed in 64s\n",
            ),
            id="a-step-that-ended-long-before-the-limit",
        ),
        pytest.param(
            (
                1,
                "download timed out after 5 s, trying again\n✅ Setup passed in 9.00s\n"
                "✅ Tests passed in 30.00s\n",
            ),
            id="a-limit-in-an-otherwise-green-log",
        ),
        pytest.param(
            (
                1,
                "..........F.....TIMEOUT: command exceeded 60.0s limit (60.3s elapsed).\n"
                "❌ Test: RSpec failed in 60.65s\n",
            ),
            id="a-failed-test-in-the-progress-row",
        ),
        pytest.param(
            (124, "ValueError: no such column\ntimed out after 60s\n"),
            id="an-exception-before-the-limit",
        ),
        pytest.param(
            (1, "lint: 4 violations\ntimed out after 60s\n"), id="a-violation-before-the-limit"
        ),
        pytest.param((1, _CLOSING), id="a-closing-line-alone"),
        pytest.param((1, "make: *** [Makefile:4: lint] Error 1\n"), id="a-make-target"),
        pytest.param((1, "all good\n"), id="no-reason-at-all"),
    ],
)
def test_anything_else_stays_a_real_failure(tmp_path: Path, run: tuple[int, str]) -> None:
    result = _check(tmp_path, run)

    assert not result.only_time_failed
    assert result.routes_back_to_development
    assert "on time only" not in result.feedback()


def test_a_step_that_fails_after_an_exhausted_budget_is_no_time_failure() -> None:
    lines = ["budget exhausted, skipping the rest", "❌ Lint failed in 2.00s"]

    assert not failed_on_time_only(lines, stopped_by_limit=False)


def test_very_long_output_is_judged_quickly(tmp_path: Path) -> None:
    dots = "." * 100_000
    run = (1, f"{dots}\n{dots}TIMEOUT: command exceeded 60.0s limit (60.2s elapsed).\n")

    assert _check(tmp_path, run).only_time_failed


def test_very_many_blank_lines_are_judged_quickly(tmp_path: Path) -> None:
    blank = "\n" * 40_000
    run = (1, f"{blank}TIMEOUT: command exceeded 60.0s limit (60.2s elapsed).\n")

    assert _check(tmp_path, run).only_time_failed


def test_the_rounds_are_counted_across_the_steps(tmp_path: Path) -> None:
    warnings: list[str] = []
    sink = logger.add(lambda message: warnings.append(str(message)), level="WARNING")
    try:
        sent_back = []
        for tree in range(MAX_PUBLICATION_GATE_FAILURES + 2):
            _check(tmp_path, _SLOW_RUNS[tree % len(_SLOW_RUNS)], tree)
            sent_back.append(_goes_back(tmp_path))
    finally:
        logger.remove(sink)

    assert sent_back == [True] * MAX_PUBLICATION_GATE_FAILURES + [False, False]
    assert "round 1 of 5" in warnings[0]
    assert "the run moves on" in warnings[-1]
    assert "too slow" in warnings[-1]


def test_a_run_that_moved_on_still_tells_planning_that_the_gate_is_too_slow(
    tmp_path: Path,
) -> None:
    for tree in range(MAX_PUBLICATION_GATE_FAILURES + 1):
        _check(tmp_path, _RUBOCOP, tree)
        _goes_back(tmp_path)

    notice = red_gate_planning_notice(
        tmp_path, tree_of=lambda *_: f"{MAX_PUBLICATION_GATE_FAILURES:040x}"
    )

    assert "THE VERIFY COMMAND IS TOO SLOW" in notice
    assert "Slowest steps: Style: Ruby (60 s), Test: RSpec (52 s)" in notice
    assert "do not raise a limit" in notice


@pytest.mark.parametrize(
    ("between", "rounds"),
    [
        pytest.param((0, "ok\n"), 1, id="a-pass-starts-again"),
        pytest.param(_LINT_FAILED, 3, id="a-real-failure"),
        pytest.param((3, "Verification deadline exhausted (525s)\n"), 3, id="a-landed-deadline"),
        pytest.param((-15, "killed\n"), 3, id="a-killed-run"),
    ],
)
def test_only_a_pass_starts_the_count_again(
    tmp_path: Path, between: tuple[int, str], rounds: int
) -> None:
    for tree, run in enumerate([_RUBOCOP, _RSPEC]):
        _check(tmp_path, run, tree)
        assert _goes_back(tmp_path)
    _check(tmp_path, between, 10)
    _check(tmp_path, _WHOLE_RUN, 11)
    assert _goes_back(tmp_path)

    record = json.loads(publication_gate_record_path(tmp_path).read_text(encoding="utf-8"))
    assert record["route_backs"] == rounds


def test_time_limits_and_real_failures_share_the_rounds(tmp_path: Path) -> None:
    sent_back = []
    for tree in range(MAX_PUBLICATION_GATE_FAILURES):
        _check(tmp_path, _SLOW_RUNS[tree % len(_SLOW_RUNS)], 2 * tree)
        sent_back.append(_goes_back(tmp_path))
        real = (1, f"[verify] FAILED: step {'abcdefgh'[tree]}\n")
        assert not _check(tmp_path, real, 2 * tree + 1).only_time_failed
        sent_back.append(_goes_back(tmp_path))

    assert sent_back == [True] * MAX_PUBLICATION_GATE_FAILURES + [False] * 5

    _check(tmp_path, (0, "ok\n"), 100)
    _check(tmp_path, _RUBOCOP, 101)
    assert _goes_back(tmp_path)


_RETRIED = "WARN client: request to /health timed out after 5s, retrying\n"


@pytest.mark.parametrize(
    "output",
    [
        "Schema drift: regenerate the client\n\u274c Contracts failed in 30.2s\n",
        "Schema drift: regenerate the client\nThe build failed.\n",
        "make: *** [Makefile:3: test] Error 1\n",
        "error[E0308]: mismatched types\n",
        "Segmentation fault (core dumped)\n",
    ],
)
def test_a_harmless_timeout_does_not_hide_the_failure_after_it(tmp_path: Path, output: str) -> None:
    assert not _check(tmp_path, (1, _RETRIED + output)).only_time_failed


@pytest.mark.parametrize(
    "failure",
    [
        "thread 'main' panicked at src/lib.rs:4:5:",
        "not ok 3 - adds",
        "Segmentation fault (core dumped)",
        "would reformat a.py",
    ],
)
@pytest.mark.parametrize("end", [(1, "Test: slow timed out after 60s\n"), (124, "")])
def test_a_time_limit_does_not_hide_the_failure_before_it(
    tmp_path: Path, failure: str, end: tuple[int, str]
) -> None:
    exit_code, last = end
    assert not _check(tmp_path, (exit_code, f"{failure}\n{last}")).only_time_failed


def test_a_harmless_timeout_leaves_a_gate_stopped_by_its_limit_a_time_failure(
    tmp_path: Path,
) -> None:
    assert _check(tmp_path, (124, f"{_RETRIED}building\n")).only_time_failed


def test_development_hears_that_only_time_failed(tmp_path: Path) -> None:
    _check(tmp_path, _RSPEC, 1)
    assert _goes_back(tmp_path)

    feedback = _check(tmp_path, _RUBOCOP, 2).feedback()

    assert "It is too slow: no other failure was seen" in feedback
    assert "do not raise a limit" in feedback
    assert "This is round 2 of 5" in feedback
    assert "3 more can follow" in feedback
    assert (
        "Slowest steps: Style: Ruby (60 s), Test: RSpec (52 s), Types: Python (45 s), "
        "Test: Python (42 s), Test: Cucumber (41 s)."
    ) in feedback


def test_a_run_that_ralph_stops_keeps_what_the_gate_had_said(tmp_path: Path) -> None:
    policy = tmp_path / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True)
    policy.write_text(
        "RALPH-FACT: authoritative_verify_command: `echo 2 failed; sleep 30`\n", encoding="utf-8"
    )

    result = check_publication_gate(
        tmp_path, "HEAD", timeout_seconds=0.3, tree_of=lambda *_: "a" * 40
    )

    assert result is not None
    assert result.timed_out
    assert "2 failed" in result.output_tail
    assert not result.only_time_failed
