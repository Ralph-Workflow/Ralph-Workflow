from __future__ import annotations

import time
from typing import TYPE_CHECKING

import pytest

from ralph.pipeline.gate_fallout import fallout_hints
from ralph.pipeline.publication_gate import (
    PublicationGateResult,
    PublicationGateRun,
    check_publication_gate,
)

if TYPE_CHECKING:
    from pathlib import Path

_SIGNAL = "      SIGTERM (SignalException)\n      ./features/steps.rb:196:in 'block in <main>'\n"
_REFUSED = (
    "      Failed to open TCP connection to 127.0.0.1:9529 (Connection refused - connect(2) for "
    '"127.0.0.1" port 9529) (Errno::ECONNREFUSED)\n'
)
_COUNT = "8 scenarios (2 failed, 6 passed)\n40 steps (2 failed, 3 skipped, 35 passed)\n"
_NO_MATCH = '      expected to find css "main" but there were no matches (Browser::NotMet)\n'
_STEP = "❌ Test: Scenarios failed in 56.41s\n"
_CANNOT_TELL = "cannot tell whether something failed before the signal"
_READ_FIRST = "first read what each group named here printed before its stop signal"


def _limit(lane: int) -> str:
    return (
        f"TIMEOUT: lane (group-{lane}) exceeded 55.0s limit. Enforcement mechanism: the runner "
        "terminates the process group with SIGTERM.\n"
    )


def _hints(output: str) -> list[str]:
    return fallout_hints(output.splitlines())


_AT_1319 = (
    "5 scenarios (5 passed)\nLANE group-1: 5 scenarios, 53.8s\n"
    f"{_SIGNAL}{_REFUSED}6 scenarios (1 failed, 5 passed)\n{_limit(2)}"
    f"{_SIGNAL}{_REFUSED}{_REFUSED}9 scenarios (2 failed, 7 passed)\n{_limit(3)}"
    f"{_SIGNAL}{_REFUSED}{_REFUSED}8 scenarios (2 failed, 6 passed)\n{_limit(4)}{_STEP}"
    f"{_limit(5)}{_limit(6)}"
    "  1) Page renders the figure\n     1.1) Failure/Error: browser.run\n          EOFError:\n"
    "          # SignalException:\n          #   SIGTERM\n"
    "     1.2) Failure/Error: TCPSocket.open\n          Errno::ECONNREFUSED:\n"
    f"          # /home/{_limit(8)}{_limit(9)}❌ Test: Browser failed in 58.38s\n"
)
_AT_1404 = (
    f"{_SIGNAL}8 scenarios (1 failed, 7 passed)\n{_limit(2)}7 scenarios (7 passed)\n"
    f"{_SIGNAL}{_REFUSED}8 scenarios (1 failed, 7 passed)\n{_limit(4)}{_STEP}"
    "  1) Landing page\n     1.1) Failure/Error: tcp_server = TCPServer.new(host, port)\n"
    f"1 example, 1 failure\n{_limit(10)}❌ Test: Browser failed in 56.65s\n"
)
_AT_1459 = (
    f"{_SIGNAL}      undefined method 'first' for nil (NoMethodError)\n{_REFUSED}{_limit(1)}"
    f"{_NO_MATCH}{_SIGNAL}{_REFUSED}8 scenarios (3 failed, 5 passed)\n{_limit(2)}"
    f"{_SIGNAL}{_REFUSED}7 scenarios (3 failed, 4 passed)\n{_limit(3)}{_STEP}"
)
_AT_1525 = f"{_limit(1)}5 scenarios (5 passed)\n{_SIGNAL}{_REFUSED}{_COUNT}{_limit(2)}{_STEP}"


@pytest.mark.parametrize(
    ("output", "groups"),
    [
        pytest.param(_AT_1319, [2, 3, 4], id="13-19"),
        pytest.param(_AT_1404, [2, 4], id="14-04"),
        pytest.param(_AT_1459, [1, 2, 3], id="14-59"),
        pytest.param(_AT_1525, [2], id="15-25"),
    ],
)
def test_each_stopped_group_gets_its_hint(output: str, groups: list[int]) -> None:
    *hints, reading = _hints(output)

    assert [hint.split(" was stopped")[0] for hint in hints] == [
        f"Group lane (group-{group})" for group in groups
    ]
    assert all("at its time limit (55 s)" in hint for hint in hints)
    assert _CANNOT_TELL in reading and _READ_FIRST in reading


def test_only_the_first_failure_after_the_signal_is_placed_after_it() -> None:
    hint, reading = _hints(f"{_SIGNAL}{_REFUSED}{_COUNT}{_limit(2)}")

    assert "First failure after the stop signal: `Failed to open TCP connection" in hint
    assert "Count of the whole group: `8 scenarios (2 failed, 6 passed)`." in hint
    assert "a group's count covers both" in reading


_EARLIER = [
    *(_NO_MATCH, "\u2715 adds numbers (3 ms)\n", "1) Page renders (FAILED - 1)\n"),
    *("\u25cf sum \u203a adds\n", "not ok 3 - adds numbers\n", "..F.. [ 40%]\n"),
    *("E   assert 1 == 2\n", "panic: runtime error\n", "Segmentation fault\n"),
    "a form that no one has thought of\n",
]


@pytest.mark.parametrize("earlier", _EARLIER)
def test_an_earlier_failure_of_any_form_is_never_called_a_consequence(earlier: str) -> None:
    after_the_signal = f"{_SIGNAL}{_REFUSED}{_COUNT}{_limit(2)}"

    hint, reading = _hints(f"{earlier}{after_the_signal}")

    assert earlier.strip() not in hint
    assert _CANNOT_TELL in reading and _READ_FIRST in reading
    assert [hint, reading] == _hints(after_the_signal)


def test_long_lines_cost_little_time() -> None:
    long = ["." * 1000, f"a{' ' * 997}b"] * 50
    output = [*_SIGNAL.splitlines(), *long, *_REFUSED.splitlines(), *_limit(2).splitlines()]
    started = time.process_time()

    assert fallout_hints(output)

    assert time.process_time() - started < 0.5


@pytest.mark.parametrize(
    "output",
    [
        pytest.param(f"{_REFUSED}{_COUNT}{_limit(2)}", id="no-signal"),
        pytest.param(f"{_SIGNAL}{_REFUSED}{_COUNT}{_STEP}{_limit(2)}", id="no-limit-in-the-step"),
        pytest.param(f"{_SIGNAL}{_REFUSED}{_COUNT}", id="no-limit"),
        pytest.param(f"{_SIGNAL}{_limit(2)}", id="no-failure"),
        pytest.param(f"{_REFUSED}{_SIGNAL}{_limit(2)}", id="only-a-failure-before"),
        pytest.param(f"{_limit(1)}{_REFUSED}{_COUNT}{_limit(2)}", id="signal-only-as-a-name"),
        pytest.param(f"{_SIGNAL}{_REFUSED}request timed out after 5s\n", id="only-a-retry"),
        pytest.param(
            f"{_SIGNAL}    Then it shows NoError: # features/a.rb:3\n{_limit(2)}",
            id="a-listed-step",
        ),
    ],
)
def test_no_hint_without_signal_failure_and_limit_in_this_order(output: str) -> None:
    assert _hints(output) == []


def _check(root: Path, output: str) -> PublicationGateResult:
    policy = root / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text("RALPH-FACT: authoritative_verify_command: `check`\n", encoding="utf-8")
    result = check_publication_gate(
        root,
        "HEAD",
        runner=lambda *_: PublicationGateRun(1, output, elapsed_seconds=60.0),
        tree_of=lambda *_: "a" * 40,
    )
    assert result is not None
    return result


def test_the_instructions_carry_the_hint_and_the_check_stays_red(tmp_path: Path) -> None:
    result = _check(tmp_path, _AT_1525)

    assert not result.only_time_failed and not result.unproven
    told = result.feedback()
    assert "Fix the failures below so the gate passes." in told
    assert told.index("Group lane (group-2) was stopped") < told.index("2 failed, 3 skipped")
    assert told.index("Group lane (group-2) was stopped") < told.index(_READ_FIRST)


def test_the_hint_names_no_further_failed_step(tmp_path: Path) -> None:
    told = _check(tmp_path, _AT_1525).feedback()

    assert "Failed steps named in the output: Test: Scenarios." in told
