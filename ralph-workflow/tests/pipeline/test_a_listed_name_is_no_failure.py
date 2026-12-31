from __future__ import annotations

import pytest

from ralph.pipeline.gate_time_limit import failed_on_time_only, reported_steps, telling_lines

_AT = "# features/step_definitions/upload_steps.rb"
_LIMIT = "TIMEOUT: lane (lane-4) exceeded 55.0s limit.\n"
_ENDED = "FAILED: gate exited 124. See the policy.\n❌ Test: Cucumber failed in 55.99s\n"
_CLOSING = "CI failed in 77.22s\n"
_LISTED = (
    "  Scenario: The upload failed # /work/features/upload.feature:12\n"
    f"    When the server refuses the upload            {_AT}:325\n"
    f"    Then the page says the upload failed          {_AT}:341\n"
    f'    And the error should be exactly "It failed."  {_AT}:355\n'
    "\n"
)
_PASSED = "8 scenarios (8 passed)\n40 steps (40 passed)\n"
_BROKEN = (
    f"    Then the page shows the photo                 {_AT}:336\n"
    '      expected "a" to be shown (RSpec::Expectations::ExpectationNotMetError)\n'
    "      ./features/upload.feature:14:in `the page shows the photo'\n"
)
_UNCLASSED = (
    f"    Then the upload failed                        {_AT}:341\n"
    "      expected: 1\n"
    "           got: 2\n"
    "      ./features/upload.feature:14:in `the upload failed'\n"
)


def _on_time(output: str) -> bool:
    return failed_on_time_only(output.splitlines(), stopped_by_limit=False)


@pytest.mark.parametrize(
    "broken",
    [
        pytest.param(_BROKEN, id="an-exception"),
        pytest.param(_UNCLASSED, id="only-a-backtrace"),
        pytest.param(
            f"    Then the upload failed  {_AT}:3 0.012s\n      Assertion Failed: no\n", id="behave"
        ),
        pytest.param("8 scenarios (1 failed, 7 passed)\n", id="scenario-count"),
        pytest.param("40 steps (1 failed, 4 skipped, 35 passed)\n", id="step-count"),
        pytest.param("  says the upload failed (FAILED - 1)\n1 example, 1 failure\n", id="rspec"),
        pytest.param("a.py::test_a FAILED [ 50%]\n1 failed, 2 passed in 3s\n", id="pytest"),
        pytest.param("  ✕ shows the photo (5 ms)\n", id="jest"),
    ],
)
@pytest.mark.parametrize("before_the_limit", [True, False])
def test_a_real_failure_among_listed_names_stays_red(broken: str, before_the_limit: bool) -> None:
    parts = (broken, _LIMIT) if before_the_limit else (_LIMIT, broken)

    assert not _on_time(f"{_LISTED}{''.join(parts)}{_ENDED}{_CLOSING}")


@pytest.mark.parametrize(
    "line",
    [
        pytest.param("    Then the upload failed", id="no-place"),
        pytest.param("    Then it failed # features/upload.feature:12", id="undefined-step"),
        pytest.param("a.py::test_a FAILED b.py::test_error PASSED", id="two-verdicts"),
        pytest.param("  ✓ types FAILED", id="ticked-failure"),
        pytest.param("  ✓ shows an error when the upload failed (5 ms)", id="ticked-jest-test"),
        pytest.param("  ✓ checked 3 files, 1 error", id="ticked-with-a-count"),
        pytest.param("  ✓ checked, error: no such file", id="ticked-with-an-error"),
        pytest.param("✓ upload failed", id="ticked-at-the-margin"),
        pytest.param("  says the upload failed", id="plain-text"),
        pytest.param("test_a (tests.A.test_a) ... ERROR", id="unittest-error"),
    ],
)
def test_a_line_that_is_not_surely_a_listing_is_judged_as_before(line: str) -> None:
    assert not _on_time(f"{line}\n{_LIMIT}{_ENDED}{_CLOSING}")


@pytest.mark.parametrize(
    "listed",
    [
        pytest.param(_LISTED, id="cucumber"),
        pytest.param(f"    Then it failed {_AT}:3 0.012s\n", id="behave"),
        pytest.param("tests/a.py::test_a_failed_one[error] PASSED [ 12%]\n", id="pytest"),
        pytest.param("[gw0] [ 12%] PASSED tests/a.py::test_it[an error]\n", id="pytest-xdist"),
        pytest.param("test_a (tests.A.error) ... ok\n", id="unittest"),
    ],
)
def test_a_listed_name_does_not_make_a_time_limit_a_real_failure(listed: str) -> None:
    assert _on_time(f"{listed}{_PASSED}{_LIMIT}{_ENDED}{_CLOSING}")


def test_a_listed_name_is_no_time_limit() -> None:
    listed = f"    Then the request timed out after 5 seconds {_AT}:9\n"

    assert not _on_time(f"{listed}❌ Lint failed in 5s\n")
    assert not _on_time(f"job timed out after 60s\nmore\n{listed}")


def test_a_listed_name_is_no_step_of_the_gate() -> None:
    listed = f"    Then the job failed in 5 seconds {_AT}:9\n"
    lines = f"{listed}✅ Lint passed in 3s\n".splitlines()

    assert reported_steps(lines) == ("Lint",)
    assert telling_lines(lines) == ["✅ Lint passed in 3s"]


def test_a_step_that_the_limit_stopped_is_no_exception_of_its_own() -> None:
    stopped = (
        f"    Then the page shows the photo {_AT}:336\n"
        "      SIGTERM (SignalException)\n"
        "      ./features/upload.feature:14:in `the page shows the photo'\n"
    )

    assert _on_time(f"{_LISTED}{_LIMIT}{stopped}{_ENDED}{_CLOSING}")
