from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.pipeline.publication_gate import (
    PublicationGateResult,
    PublicationGateRun,
    check_publication_gate,
)
from tests._gate_passed_before import gate_passed_before

if TYPE_CHECKING:
    from pathlib import Path

_BUN = 'error: script "test:unit" exited with code 143\n'
_STOPPED = "TIMEOUT: command exceeded 33.7s limit (34.46s elapsed).\n"
_UNIT = "❌ Test: unit failed in 34.82s\n"
_SLOW = "TIMEOUT: command exceeded 60.0s limit (60.73s elapsed).\n❌ Test: slow failed in 61.19s\n"
_END = "CI failed in 94.47s\nFAILED: gate exited 1. Fix the underlying violation.\n"


def _check(root: Path, output: str) -> PublicationGateResult:
    policy = root / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text("RALPH-FACT: authoritative_verify_command: `make verify`\n", encoding="utf-8")
    gate_passed_before(root)
    result = check_publication_gate(
        root,
        "HEAD",
        runner=lambda *_: PublicationGateRun(1, output, elapsed_seconds=96.0),
        tree_of=lambda *_: "1" * 40,
    )
    assert result is not None
    return result


def test_several_steps_at_their_limits_are_named_with_the_wrapper_among_them(
    tmp_path: Path,
) -> None:
    result = _check(tmp_path, f"✅ Lint passed in 7.61s\n{_BUN}{_STOPPED}{_UNIT}{_SLOW}{_END}")

    assert result.only_time_failed
    assert result.steps_cut_off == ("Test: unit (35 s)", "Test: slow (61 s)")
    assert "Fix the failures below" not in result.feedback()


def test_one_step_at_its_limit_is_named_without_lines_of_the_step_that_passed_before_it(
    tmp_path: Path,
) -> None:
    passed = (
        "Test: browser\n  Scenario: Visitor sees one way forward\n"
        "    Then I should see the headline\n\n7 scenarios (7 passed)\n39 steps (39 passed)\n"
        "✅ Test: browser passed in 50.84s\n\n"
    )

    result = _check(
        tmp_path, f"{passed}Test: unit\n$ uv run pytest -q\n{_BUN}{_STOPPED}{_UNIT}{_END}"
    )

    assert result.only_time_failed
    assert result.steps_cut_off == ("Test: unit (35 s)",)
    assert "Lines around the failure" not in result.feedback()


@pytest.mark.parametrize(
    "told_before",
    ["Test: unit\n$ uv run pytest -q\n", "........ [ 72%]\n..s.....\n", "\n"],
)
def test_what_a_step_shows_without_a_failure_does_not_matter(
    tmp_path: Path, told_before: str
) -> None:
    explained = (
        "Enforcement mechanism: script/run_with_timeout.py ends the process group at the cap.\n"
        "Requirement: a slow gate is a DEFECT to diagnose, never a budget to raise. Diagnostic "
        "contract: gate-script-policy.md § Failure output.\n"
    )
    output = f"✅ Setup passed in 9.00s\n\n{told_before}{_BUN}{_STOPPED}{explained}{_UNIT}{_END}"

    assert _check(tmp_path, output).only_time_failed


@pytest.mark.parametrize(
    "wrapper",
    [
        _BUN,
        _BUN.replace("143", "137"),
        "error Command failed with exit code 143.\n",
        " ELIFECYCLE  Command failed with exit code 143.\n",
        f"{_BUN}{_BUN.replace('test:unit', 'test')}",
    ],
)
@pytest.mark.parametrize("wrapper_first", [True, False])
def test_the_exit_of_a_wrapper_belongs_to_the_limit_of_its_step(
    tmp_path: Path, wrapper: str, wrapper_first: bool
) -> None:
    block = f"{wrapper}{_STOPPED}" if wrapper_first else f"{_STOPPED}{wrapper}"

    assert _check(tmp_path, f"{block}{_UNIT}{_END}").only_time_failed


@pytest.mark.parametrize(
    "output",
    [
        pytest.param(f"{_BUN}{_UNIT}{_END}", id="no-limit-at-all"),
        pytest.param(f"{_BUN}{_UNIT}{_SLOW}{_END}", id="the-limit-of-the-next-step"),
        pytest.param(f"{_SLOW}{_BUN}{_UNIT}{_END}", id="the-limit-of-the-step-before"),
        pytest.param(f"{_SLOW}{_BUN}{_END}", id="without-a-step-of-its-own"),
        pytest.param(f"{_BUN}{_STOPPED}{_END}", id="without-any-step"),
        pytest.param(
            f"  1) saves the order\n98 passed in 6.27s\n{_BUN}{_STOPPED}{_UNIT}{_END}",
            id="a-failure-before-a-summary-in-the-step",
        ),
        pytest.param(
            f"{_BUN}{_STOPPED}✅ Test: unit passed in 34.82s\n{_SLOW}{_END}",
            id="a-step-that-passed",
        ),
        pytest.param(f"FE\n{_BUN}{_STOPPED}{_UNIT}{_END}", id="a-short-row-with-failures"),
        pytest.param(
            f"Requirement: an order is saved\n{_BUN}{_STOPPED}{_UNIT}{_END}",
            id="an-explanation-before-the-limit",
        ),
        pytest.param(
            f"{_BUN}{_STOPPED}$ uv run pytest -q\n{_UNIT}{_END}", id="a-command-after-the-limit"
        ),
        pytest.param(
            f"retry: timed out after 5s\n✅ Build passed in 9.00s\n{_BUN}"
            f"❌ Test: unit failed in 5.20s\n{_END}",
            id="the-limit-of-a-passed-build",
        ),
        pytest.param(
            f"{_STOPPED}❌ Build failed in 34.80s\n{_BUN}{_UNIT}{_END}",
            id="the-limit-of-a-failed-build",
        ),
        pytest.param(f"{_BUN}timed out after 33s\n{_UNIT}{_END}", id="a-limit-of-something-else"),
        pytest.param(f"{_STOPPED}{_BUN}{_STOPPED}{_UNIT}{_END}", id="two-limits-in-one-step"),
        *(
            pytest.param(block + _UNIT + _END, id=f"{place}-{name}")
            for name, text in (
                ("mocha", "  1) saves the order\n"),
                ("jest", "  \u25cf App \u203a renders\n"),
                ("assertion", "expected 3 to equal 4\n"),
                ("unknown-text", "the order was not saved\n"),
            )
            for place, block in (
                ("before", f"{text}{_BUN}{_STOPPED}"),
                ("after", f"{_BUN}{_STOPPED}{text}"),
            )
        ),
        pytest.param(
            f"{_BUN}exited with code 124\n{_UNIT}{_END}", id="a-limit-without-its-seconds"
        ),
        pytest.param(
            f"{_BUN}{_STOPPED}❌ Test: unit failed in 3.10s\n{_END}",
            id="ended-long-before-the-limit",
        ),
        pytest.param(
            f"{_BUN}retry: timed out after 5s\n✅ Setup passed in 9.00s\n{_SLOW}{_END}",
            id="in-a-step-that-passed",
        ),
        pytest.param(
            f"{_BUN}budget exhausted\n❌ Test: unit failed in 34.82s\n{_END}",
            id="a-limit-not-named",
        ),
        pytest.param(f"{_BUN.replace('143', '1')}{_STOPPED}{_UNIT}{_END}", id="another-exit-code"),
        pytest.param(f"{_BUN.replace('143', '1430')}{_STOPPED}{_UNIT}{_END}", id="a-longer-number"),
        pytest.param(
            f"2 failed, exited with code 143\n{_STOPPED}{_UNIT}{_END}", id="a-count-of-failures"
        ),
        pytest.param(
            f"1 failed, 98 passed in 6.27s\n{_BUN}{_STOPPED}{_UNIT}{_END}",
            id="a-failed-test-before-the-limit",
        ),
        pytest.param(
            f"FAILED tests/test_app.py::test_new\n{_BUN}{_STOPPED}{_UNIT}{_END}",
            id="a-named-test-before-the-limit",
        ),
        pytest.param(
            f"..F.....\n{_BUN}{_STOPPED}{_UNIT}{_END}", id="a-failed-test-in-the-progress-row"
        ),
        pytest.param(
            f"{_BUN}{_STOPPED}{_UNIT}src/a.ts(3,1): error TS2322: no\n"
            f"❌ Types failed in 3.10s\n{_END}",
            id="a-real-failure-in-another-step",
        ),
        pytest.param(
            f"ValueError: no such column\n{_BUN}{_STOPPED}{_UNIT}{_END}", id="an-exception"
        ),
    ],
)
def test_a_real_failure_is_never_taken_for_time(tmp_path: Path, output: str) -> None:
    result = _check(tmp_path, output)

    assert not result.only_time_failed
    assert result.steps_cut_off == ()
