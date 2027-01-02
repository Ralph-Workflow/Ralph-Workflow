from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.pipeline.gate_stopped_lanes import without_what_follows_from_a_stopped_lane
from ralph.pipeline.publication_gate import (
    PublicationGateResult,
    PublicationGateRun,
    check_publication_gate,
)

if TYPE_CHECKING:
    from pathlib import Path

_STOP = (
    "      SIGTERM (SignalException)\n"
    "      ./features/steps/list.rb:23:in `a reader with no lists'\n"
)
_TRACE = "      ./features/steps/hooks.rb:6:in 'block in <main>'\n"
_REFUSED = (
    "      Failed to open TCP connection to 127.0.0.1:9529 (Connection refused - connect(2) for "
    f'"127.0.0.1" port 9529) (Errno::ECONNREFUSED)\n{_TRACE}'
)
_ELSEWHERE = _REFUSED.replace("127.0.0.1", "192.0.2.7")
_WRONG = f"      expected: 3\n           got: 4\n{_TRACE}"
_FEATURE = (
    "Using the default profile...\n@browser\nFeature: Lists\n\n"
    "  Scenario: The reader sees why an upload failed # /work/features/list.feature:4\n"
    "Capybara starting Puma...\n* Version 8.2.1, codename: Windows 96\n"
    "* Min threads: 0, max threads: 4\n* Listening on http://127.0.0.1:20827\n"
    "    Given a reader with one list # features/steps/list.rb:12\n\n"
)
_TESTS_FAIL = "1 example, 1 failure\n"


def _scenario(line: int, first: str = "", later: str = "") -> str:
    return (
        f"  @browser\n  Scenario: The list opens # /work/features/list.feature:{line}\n"
        f"    Given a reader with no lists # features/steps/list.rb:19\n{first}"
        f"    When the reader opens the list # features/steps/list.rb:37\n{later}\n"
    )


_STOPPED = f"{_FEATURE}{_scenario(11, _STOP, _REFUSED)}{_scenario(19, _REFUSED)}"


def _limit(lane: str) -> str:
    return (
        f"TIMEOUT: browser lane ({lane}) exceeded 55.0s limit. Enforcement mechanism: the runner "
        "terminates the process group with SIGTERM then SIGKILL.\n"
    )


def _ends(lane: str) -> str:
    return f"LANE {lane}: 7 scenarios, 58.1s\n"


_FIRST = f"{_STOPPED}{_limit('group-1')}{_ends('group-1')}"
_SECOND = f"{_STOPPED}{_limit('group-2')}{_ends('group-2')}"
_RESULT = (
    "FAILED: gate exited 124.\nGate duration: 59.46s (exit 124)\n❌ Scenarios failed in 60.5s\n"
)
_OTHER_STEP = (
    "\nUnit\nTIMEOUT: command exceeded 60.0s limit (61.95s elapsed).\n❌ Unit failed in 62.50s\n"
)
_END = "\nCI failed in 101.47s\n"


def _check(root: Path, lanes: str, other: str = _OTHER_STEP) -> PublicationGateResult:
    policy = root / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text("RALPH-FACT: authoritative_verify_command: `bin/ci`\n", encoding="utf-8")
    output = f"✅ Lint passed in 3.1s\n\nScenarios\n{lanes}{_RESULT}{other}{_END}"
    result = check_publication_gate(
        root,
        "HEAD",
        runner=lambda *_: PublicationGateRun(1, output, elapsed_seconds=103.2),
        tree_of=lambda *_: "a" * 40,
    )
    assert result is not None
    return result


@pytest.mark.parametrize(
    "lanes",
    [
        pytest.param(f"{_FIRST}{_SECOND}", id="each-limit-in-its-own-lane"),
        pytest.param(
            f"{_STOPPED}{_limit('group-1')}{_limit('group-2')}{_ends('group-1')}"
            f"{_STOPPED}{_ends('group-2')}",
            id="both-limits-in-the-first-lane",
        ),
        pytest.param(
            f"{_FEATURE}8 scenarios (8 passed)\n40 steps (40 passed)\n{_ends('group-0')}{_FIRST}",
            id="beside-a-lane-that-passed",
        ),
        pytest.param(
            f"{_FIRST}{_SECOND}".replace("127.0.0.1", "localhost"), id="the-machine-by-its-name"
        ),
        pytest.param(
            f"{_FIRST}{_SECOND}".replace("Connection refused", "Connection reset by peer").replace(
                "ECONNREFUSED", "ECONNRESET"
            ),
            id="a-broken-connection",
        ),
    ],
)
def test_what_follows_from_the_stop_of_a_lane_is_no_failure(tmp_path: Path, lanes: str) -> None:
    result = _check(tmp_path, lanes)

    assert result.only_time_failed
    assert result.steps_cut_off == ("Scenarios (60 s)", "Unit (62 s)")


def test_a_lane_without_a_summary_ended_early_and_did_not_pass(tmp_path: Path) -> None:
    result = _check(tmp_path, f"{_FIRST}{_SECOND}")

    assert not result.passed
    assert result.steps_passed == ("Lint",)
    assert result.scenarios_ended_by_the_stop == 2
    assert "it ended early, and what it had not run yet is unknown" in result.feedback()
    assert "Fix the failures below" not in result.feedback()


@pytest.mark.parametrize(
    "lane",
    [
        pytest.param(f"{_scenario(9, _WRONG)}{_scenario(11, _STOP, _REFUSED)}", id="before"),
        pytest.param(
            f"{_scenario(9, _REFUSED)}{_scenario(11, _STOP, _REFUSED)}",
            id="a-refused-connection-before",
        ),
        pytest.param(_scenario(11, f"{_REFUSED}{_STOP}", _REFUSED), id="before-in-the-same-step"),
        pytest.param(
            f"  1) saves the order\n98 passed in 6.27s\n{_scenario(11, _STOP, _REFUSED)}",
            id="before-an-inner-summary",
        ),
        pytest.param(f"  1) saves the order\n{_scenario(11, _STOP, _REFUSED)}", id="unknown-text"),
        pytest.param(f"{_scenario(11, _STOP, _REFUSED)}{_scenario(19, _WRONG)}", id="after"),
        pytest.param(
            f"{_scenario(11, _STOP, _REFUSED)}saves the order: no\n", id="unknown-text-after"
        ),
        pytest.param(f"{_scenario(11, _STOP, _ELSEWHERE)}", id="another-machine"),
        pytest.param(f"{_scenario(11, '', _REFUSED)}", id="no-stop-signal"),
        pytest.param(
            f"{_scenario(11, _STOP, _REFUSED)}{_scenario(19, _STOP, _REFUSED)}",
            id="the-stops-of-two-lanes",
        ),
        pytest.param(
            f"{_scenario(11, _STOP, _REFUSED)}8 scenarios (3 failed, 5 passed)\n",
            id="a-summary-with-more-failures",
        ),
    ],
)
def test_a_real_failure_in_a_stopped_lane_stays_one(tmp_path: Path, lane: str) -> None:
    first = f"{_FEATURE}{lane}{_limit('group-1')}{_ends('group-1')}"

    result = _check(tmp_path, f"{first}{_SECOND}")

    assert not result.only_time_failed
    assert "Fix the failures below" in result.feedback()


@pytest.mark.parametrize(
    "lanes",
    [
        pytest.param(
            f"{_FEATURE}{_scenario(9, _REFUSED)}{_ends('group-0')}{_FIRST}", id="in-another-lane"
        ),
        pytest.param(f"{_FIRST}{_STOPPED}{_ends('group-2')}", id="a-stopped-lane-without-a-limit"),
        pytest.param(
            f"{_STOPPED}{_STOPPED}{_limit('group-1')}{_limit('group-2')}"
            f"{_ends('group-1')}{_ends('group-2')}",
            id="lanes-that-cannot-be-told-apart",
        ),
        pytest.param(f"{_FIRST}{_ends('group-1')}", id="a-lane-named-twice"),
        pytest.param(
            f"{_STOPPED}{_limit('group-1')}{_FEATURE}{_scenario(30, _REFUSED)}"
            f"{_limit('group-2')}{_ends('group-2')}",
            id="a-lane-without-the-line-that-ends-it",
        ),
        pytest.param(
            f"{_STOPPED}{_limit('group-1')}Payload exceeded 1048576 limit\n{_ends('group-1')}",
            id="a-limit-that-belongs-to-no-lane",
        ),
        pytest.param(f"{_FIRST}{_STOPPED}{_ends('group-1')}", id="two-lanes-of-the-same-name"),
        pytest.param(
            f"{_STOPPED}{_limit('group-1')}{_limit('group-2')}{_ends('group-1')}{_ends('group-2')}",
            id="a-lane-without-output-of-its-own",
        ),
        pytest.param(
            f"{_STOPPED}{_ends('group-1')}{_FEATURE}{_limit('group-1')}",
            id="lanes-named-before-their-output",
        ),
        pytest.param(f"{_STOPPED}{_limit('group-1')}", id="no-line-that-ends-the-lane"),
        pytest.param(
            f"{_FIRST}{_FEATURE}{_scenario(9, _REFUSED)}", id="output-after-the-last-lane"
        ),
    ],
)
def test_what_cannot_be_assigned_to_a_stopped_lane_stays_a_failure(
    tmp_path: Path, lanes: str
) -> None:
    assert not _check(tmp_path, lanes).only_time_failed


def test_only_a_step_that_failed_can_hold_a_stopped_lane() -> None:
    failed = f"{_FIRST}❌ Scenarios failed in 60.5s".splitlines()
    passed = f"{_FIRST}✅ Scenarios passed in 60.5s".splitlines()

    assert without_what_follows_from_a_stopped_lane(failed).stopped == 1
    assert without_what_follows_from_a_stopped_lane(passed) == (passed, 0)


@pytest.mark.parametrize(
    "other",
    [
        pytest.param(_OTHER_STEP.replace("TIMEOUT", f"{_TESTS_FAIL}TIMEOUT"), id="at-its-limit"),
        pytest.param(f"\nUnit\n{_TESTS_FAIL}❌ Unit failed in 12.50s\n", id="in-time"),
    ],
)
def test_a_failure_of_another_step_at_the_same_time_stays_one(tmp_path: Path, other: str) -> None:
    result = _check(tmp_path, f"{_FIRST}{_SECOND}", other)

    assert not result.only_time_failed
    assert "Fix the failures below" in result.feedback()
