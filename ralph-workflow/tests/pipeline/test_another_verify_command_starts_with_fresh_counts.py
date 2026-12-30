from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.pipeline.publication_gate import (
    MAX_PUBLICATION_GATE_FAILURES,
    PublicationGateResult,
    PublicationGateRun,
    check_publication_gate,
    publication_gate_feedback,
)
from ralph.policy.loader import cached_default_policy_bundle

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_TOO_SLOW = (124, "building\n")
_LINT_FAILED = (1, "[verify] FAILED: lint\napp.py:3: error: bad type\n")
_KILLED = (-15, "killed\n")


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
    for tree in range(MAX_PUBLICATION_GATE_FAILURES):
        _check(root, "bin/ci", run, tree)
        assert _goes_back(root)
    _check(root, "bin/ci", run, MAX_PUBLICATION_GATE_FAILURES)
    assert not _goes_back(root)


@pytest.mark.parametrize("run", [_TOO_SLOW, _LINT_FAILED])
def test_another_command_gets_all_its_rounds(tmp_path: Path, run: tuple[int, str]) -> None:
    _use_up_the_rounds(tmp_path, run)

    result = _check(tmp_path, "bin/fast-ci", run, 100)

    assert (result.time_rounds, result.route_backs, result.consecutive_failures) == (0, 0, 1)
    assert _goes_back(tmp_path)


def test_the_kills_of_another_command_do_not_count(tmp_path: Path) -> None:
    for _ in range(2):
        assert _check(tmp_path, "bin/ci", _KILLED, 1).inconclusive

    assert _check(tmp_path, "bin/fast-ci", _KILLED, 1).inconclusive_runs == 1


@pytest.mark.parametrize(
    ("run", "kind"), [(_TOO_SLOW, "time limits"), (_LINT_FAILED, "this failure")]
)
def test_the_warning_names_the_earlier_rounds(
    tmp_path: Path, warnings: list[str], run: tuple[int, str], kind: str
) -> None:
    _use_up_the_rounds(tmp_path, run)

    assert f"(round 1 of 5 for {kind})" in warnings[0]
    assert (
        f"(round 2 of 5 for {kind}; 1 from earlier rounds with this command, also those of "
        "earlier Ralph runs)" in warnings[1]
    )
    assert f"the run moves on: all 5 rounds for {kind} are used up; 5 from earlier" in warnings[-1]
    assert "routes back to development" not in warnings[-1]
