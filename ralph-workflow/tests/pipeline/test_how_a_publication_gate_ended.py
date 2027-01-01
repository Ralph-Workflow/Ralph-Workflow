from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.pipeline.gate_ending import GateEnding, ending_of
from ralph.pipeline.gate_failure_lines import failed_steps
from ralph.pipeline.publication_gate import (
    MAX_INCONCLUSIVE_GATE_RUNS,
    PublicationGateResult,
    PublicationGateRun,
    check_publication_gate,
    last_publication_gate_result,
)

if TYPE_CHECKING:
    from pathlib import Path

_BUDGET = "test budget exhausted — wall clock exceeded\n"
_TOO_SLOW = "Lint exceeded its 60 second timeout\n❌ Lint failed in 60.2s\n"


def _run_gate(root: Path, exit_code: int, output: str, *, timed_out: bool = False) -> None:
    policy = root / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(
        "# Verification\n\nRALPH-FACT: authoritative_verify_command: `make verify`\n",
        encoding="utf-8",
    )
    check_publication_gate(
        root,
        "HEAD",
        runner=lambda *_: PublicationGateRun(
            exit_code=exit_code, output=output, timed_out=timed_out
        ),
        tree_of=lambda *_: "tree",
    )


def _recorded(root: Path) -> PublicationGateResult:
    result = last_publication_gate_result(root)
    assert result is not None
    return result


@pytest.mark.parametrize(
    ("exit_code", "output", "timed_out", "ending"),
    [
        (0, "", False, GateEnding.PASSED),
        (1, "lint failed\n", False, GateEnding.RED),
        (124, "still testing\n", True, GateEnding.TIMED_OUT),
        (127, "/bin/sh: 1: make: not found\n", False, GateEnding.NOT_STARTED),
        (2, _TOO_SLOW, False, GateEnding.TIME_ONLY),
        (-15, "", False, GateEnding.INTERRUPTED),
        (2, "[verify] CANCELLED\n", False, GateEnding.INTERRUPTED),
        (2, f"{_TOO_SLOW}❌ Types failed in 3s\n", False, GateEnding.RED),
        (2, _BUDGET, False, GateEnding.UNPROVEN),
        (2, f"❌ lint failed in 3s\n{_BUDGET}", False, GateEnding.RED),
        (2, f"make: *** [Makefile:3: lint] Error 1\n{_BUDGET}", False, GateEnding.RED),
        (-15, "❌ lint failed in 3s\n", False, GateEnding.RED),
        (2, "lint failed\n[verify] CANCELLED\n", False, GateEnding.UNPROVEN),
        (-15, "src/a.ts: type mismatch\nlint failed\n", False, GateEnding.UNPROVEN),
        (-9, "✕ adds numbers (3 ms)\n", False, GateEnding.UNPROVEN),
        (1, "✓ lint passed in 3s\nsrc/a.ts is not formatted\n", False, GateEnding.UNPROVEN),
        (-11, "Segmentation fault\n", False, GateEnding.RED),
        (-11, "", False, GateEnding.RED),
        (124, "FAILED tests/a.py::b\n", True, GateEnding.RED),
        (1, "FAILED (failures=1)\n", False, GateEnding.RED),
        (124, "FAILED (failures=1)\n", True, GateEnding.RED),
        (124, "lint failed\n", True, GateEnding.TIMED_OUT),
        (2, f"{_BUDGET}❌ Types failed in 120.6s\n", False, GateEnding.RED),
    ],
)
def test_the_record_says_how_the_gate_ended(
    tmp_path: Path, exit_code: int, output: str, timed_out: bool, ending: GateEnding
) -> None:
    _run_gate(tmp_path, exit_code, output, timed_out=timed_out)

    result = _recorded(tmp_path)

    assert ending_of(result) is ending
    assert result.passed is (ending is GateEnding.PASSED)
    assert result.never_passed is (ending is not GateEnding.PASSED)


def test_a_count_of_failures_is_not_named_as_a_failed_step() -> None:
    assert failed_steps("FAILED (failures=1)\nFAILED tests/a.py::b\n") == ["tests/a.py::b"]


@pytest.mark.parametrize(
    ("exit_code", "output"), [(-15, ""), (2, "[verify] CANCELLED\n" + "waiting\n" * 1000)]
)
def test_a_gate_that_is_interrupted_again_and_again_stays_interrupted(
    tmp_path: Path, exit_code: int, output: str
) -> None:
    for _ in range(MAX_INCONCLUSIVE_GATE_RUNS):
        _run_gate(tmp_path, exit_code, output)

    result = _recorded(tmp_path)

    assert result.unproven
    assert ending_of(result) is GateEnding.INTERRUPTED
    assert result.never_passed
