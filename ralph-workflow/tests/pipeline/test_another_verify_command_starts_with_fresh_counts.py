from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.pipeline.publication_gate import (
    MAX_PUBLICATION_GATE_FAILURES,
    PublicationGateResult,
    PublicationGateRun,
    check_publication_gate,
    last_publication_gate_result,
    publication_gate_feedback,
)
from ralph.policy.loader import cached_default_policy_bundle

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_another_command_gets_all_its_rounds": (
        "replaced by test_another_command_gets_all_its_rounds_once_it_passed: a command that "
        "has not passed in this checkout sends nothing back"
    ),
    "test_the_warning_names_the_earlier_rounds": (
        "all failures since the last pass share the rounds, so the warning no longer names a "
        "kind of failure"
    ),
}

_TOO_SLOW = (124, "building\n")
_LINT_FAILED = (1, "[verify] FAILED: lint\napp.py:3: error: bad type\n")
_KILLED = (-15, "killed\n")
_PASSED = (0, "ok\n")


@pytest.fixture
def warnings() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(lines.append, level="WARNING", format="{message}")
    yield lines
    logger.remove(sink)


def _check(root: Path, command: str, run: tuple[int, str], tree: int) -> PublicationGateResult:
    policy = root / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(f"RALPH-FACT: authoritative_verify_command: `{command}`\n", encoding="utf-8")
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


def _use_up_the_rounds(root: Path, run: tuple[int, str]) -> None:
    _check(root, "bin/ci", _PASSED, 50)
    for tree in range(MAX_PUBLICATION_GATE_FAILURES):
        _check(root, "bin/ci", run, tree)
        assert _goes_back(root)
    _check(root, "bin/ci", run, MAX_PUBLICATION_GATE_FAILURES)
    assert not _goes_back(root)


@pytest.mark.parametrize("run", [_TOO_SLOW, _LINT_FAILED])
def test_another_command_gets_all_its_rounds_once_it_passed(
    tmp_path: Path, run: tuple[int, str]
) -> None:
    _use_up_the_rounds(tmp_path, run)

    result = _check(tmp_path, "bin/fast-ci", run, 100)

    assert (result.never_passed, result.route_backs, result.consecutive_failures) == (True, 0, 1)
    assert not _goes_back(tmp_path)

    _check(tmp_path, "bin/fast-ci", _PASSED, 101)
    for tree in range(MAX_PUBLICATION_GATE_FAILURES):
        _check(tmp_path, "bin/fast-ci", run, 102 + tree)
        assert _goes_back(tmp_path)


def test_the_kills_of_another_command_do_not_count(tmp_path: Path) -> None:
    for _ in range(2):
        assert _check(tmp_path, "bin/ci", _KILLED, 1).inconclusive

    assert _check(tmp_path, "bin/fast-ci", _KILLED, 1).inconclusive_runs == 1


@pytest.mark.parametrize("run", [_TOO_SLOW, _LINT_FAILED])
def test_the_warning_names_the_earlier_rounds(
    tmp_path: Path, warnings: list[str], run: tuple[int, str]
) -> None:
    _use_up_the_rounds(tmp_path, run)

    assert "(round 1 of 5 since the last pass)" in warnings[0]
    assert "(round 2 of 5 since the last pass; also counts earlier Ralph runs)" in warnings[1]
    assert "the run moves on: all 5 rounds since the last pass are used up" in warnings[-1]
    assert "routes back to development" not in warnings[-1]
    assert "handed to development" not in warnings[-1]


@pytest.mark.parametrize("phase", ["", *cached_default_policy_bundle().pipeline.phases])
def test_the_warning_names_no_destination_that_the_phase_does_not_give(
    tmp_path: Path, warnings: list[str], phase: str
) -> None:
    policy = cached_default_policy_bundle().pipeline
    _check(tmp_path, "bin/ci", _PASSED, 1)
    red = _check(tmp_path, "bin/ci", _LINT_FAILED, 2)

    handed_over = bool(phase)
    goes_back_at_once = (
        handed_over and publication_gate_feedback(tmp_path, policy, phase) is not None
    )

    record = last_publication_gate_result(tmp_path)
    assert record is not None
    assert record.route_backs == red.route_backs + handed_over
    assert goes_back_at_once == (handed_over and policy.phases[phase].role == "commit")
    assert "uses up a round only if it is handed to development (round 1 of 5" in warnings[0]
    assert "back to development" not in warnings[0]
