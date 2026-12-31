from __future__ import annotations

from pathlib import Path

import pytest

from ralph.pipeline.gate_time_limit import failed_on_time_only
from ralph.pipeline.publication_gate import (
    PublicationGateResult,
    PublicationGateRun,
    check_publication_gate,
    last_publication_gate_result,
)
from ralph.project_policy import preflight

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_development_gets_the_facts_about_the_time": (
        "operator decision: the wording states only what was seen, so development now reads "
        "'It is too slow: no other failure was seen'; the check asks for that new text"
    ),
}

_REAL_OUTPUT = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "publication_gate"
    / "own_limit_after_passing_steps.txt"
).read_text(encoding="utf-8")
_LIMIT = "TIMEOUT: command exceeded 120.0s limit (120.58s elapsed).\n"
_STEPS = [
    *("Setup", "Style: Ruby", "Security: Brakeman code analysis", "Types: TypeScript"),
    *("Types: Python", "Policy: audits and gate scripts", "Contracts: regeneration"),
    *("Test: Cucumber", "Test: RSpec", "Test: Python"),
]
_PASSED = "".join(f"✅ {step} passed in 9.00s\n" for step in _STEPS) + (
    "102 specs passed in 41s\nCI passed in 102.98s\n"
)


def _check(root: Path, run: PublicationGateRun, tree: int) -> PublicationGateResult:
    policy = root / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text("RALPH-FACT: authoritative_verify_command: `bin/ci`\n", encoding="utf-8")
    result = check_publication_gate(
        root, "HEAD", runner=lambda *_: run, tree_of=lambda *_: f"{tree:040x}"
    )
    assert result is not None
    assert last_publication_gate_result(root) == result
    return result


def _pass(root: Path) -> None:
    _check(root, PublicationGateRun(0, _PASSED, elapsed_seconds=103.0), 1)


def _stopped(
    output: str, *, seconds: float = 120.9, pressure: float | None = 41.46
) -> PublicationGateRun:
    return PublicationGateRun(
        124, output, timed_out=True, elapsed_seconds=seconds, cpu_pressure_percent=pressure
    )


def test_the_words_of_the_limit_message_are_no_failure(tmp_path: Path) -> None:
    _pass(tmp_path)

    result = _check(tmp_path, _stopped(_REAL_OUTPUT), 2)

    assert result.only_time_failed
    assert result.routes_back_to_development
    assert "THE VERIFY COMMAND IS TOO SLOW" in result.planning_notice().for_planner


def test_only_the_citation_of_the_policy_template_is_left_out() -> None:
    starter = Path(preflight.__file__).with_name("starters") / "gate-script-policy.md"
    cited = f"Diagnostic contract: docs/{starter.name} § Failure output."

    assert "\n## Failure output\n" in starter.read_text(encoding="utf-8")
    assert failed_on_time_only([_LIMIT, cited], stopped_by_limit=True)
    assert not failed_on_time_only([cited, _LIMIT], stopped_by_limit=True)
    assert not failed_on_time_only([_LIMIT, f"{cited} Lint failed"], stopped_by_limit=True)


@pytest.mark.parametrize(
    "line",
    [
        "1 example, 1 failure",
        "lint: 4 violations",
        "Schema check failed",
        "[ERROR] /src/A.java:[3,4] cannot find symbol",
        "[error] a.scala:3: not found",
        "npm error code ELIFECYCLE",
        "violation of SC2086 in a.sh",
        "Checkstyle violations present",
        "Failure to compile",
        "Fatal error loading config",
        "docs/size-policy.md § Size limits - check failed",
        "docs/size-policy.md § Layers — 3 violations found",
    ],
)
@pytest.mark.parametrize("output", ["✅ Lint passed in 2s\n{line}\n{limit}", "{limit}{line}\n"])
def test_a_failure_beside_the_limit_is_never_called_time_only(line: str, output: str) -> None:
    lines = output.format(line=line, limit=_LIMIT).splitlines()

    assert not failed_on_time_only(lines, stopped_by_limit=True)


def test_a_failure_in_the_real_output_is_never_called_time_only(tmp_path: Path) -> None:
    _pass(tmp_path)
    output = _REAL_OUTPUT.replace("14 scenarios (14 passed)", "14 scenarios (1 failed, 13 passed)")

    result = _check(tmp_path, _stopped(output), 2)

    assert not result.only_time_failed
    feedback = result.feedback()
    assert "on time only" not in feedback
    assert "Time limit reached: 120 s." in feedback
    assert "The last pass took 103 s." in feedback
    assert "CPU pressure during this run: 41%" in feedback


def test_development_gets_the_facts_about_the_time(tmp_path: Path) -> None:
    _pass(tmp_path)

    feedback = _check(tmp_path, _stopped(_REAL_OUTPUT), 2).feedback()

    assert "It is too slow: no other failure was seen" in feedback
    assert "Time limit reached: 120 s." in feedback
    assert "The last pass took 103 s." in feedback
    assert "CPU pressure during this run: 41%" in feedback
    assert "had to wait for a free CPU" in feedback
    assert "Slowest steps: Test: Cucumber (49 s), Types: Python (44 s)" in feedback
    assert "No line with a result and a time from: Test: RSpec, Test: Python." in feedback
    assert "do not raise a limit" in feedback
    assert "This is round 1 of 5" in feedback
    assert "may be hung" not in feedback


def test_facts_that_are_not_known_are_not_claimed(tmp_path: Path) -> None:
    _check(tmp_path, PublicationGateRun(0, "ok\n"), 1)

    feedback = _check(tmp_path, _stopped(_REAL_OUTPUT, pressure=None), 2).feedback()

    assert "The last pass took" not in feedback
    assert "CPU pressure" not in feedback
    assert "No line with a result and a time from" not in feedback


def test_a_limit_that_stopped_only_a_retried_request_is_not_the_limit_reached(
    tmp_path: Path,
) -> None:
    output = "WARN client: request timed out after 5s, trying again\nbuilding\n"

    assert "Time limit reached" not in _check(tmp_path, _stopped(output), 2).feedback()


@pytest.mark.parametrize(
    ("passed", "now", "unreported"),
    [
        (["Lint", "Test"], ["Lint"], ("Test",)),
        (["Lint (2 files)", "Test"], ["Lint (4 files)"], ()),
        (["shard 3 (pid 8)", "Test"], ["shard 3 (pid 9)"], ()),
        ([f"step{number}" for number in range(80)], ["step79"], ()),
        (["Lint", "Test"], [], ("Lint", "Test")),
    ],
)
def test_steps_are_called_unreported_only_when_the_names_are_comparable(
    tmp_path: Path, passed: list[str], now: list[str], unreported: tuple[str, ...]
) -> None:
    output = "".join(f"✅ {name} passed in 1.00s\n" for name in passed)
    _check(tmp_path, PublicationGateRun(0, output, elapsed_seconds=103.0), 1)
    output = "".join(f"✅ {name} passed in 1.00s\n" for name in now)

    result = _check(tmp_path, _stopped(output + _LIMIT), 2)

    assert result.only_time_failed
    assert result.unreported_steps == unreported
    assert ("No line with a result and a time from" in result.feedback()) == bool(unreported)


def test_the_steps_of_the_last_pass_survive_failures_in_between(tmp_path: Path) -> None:
    _pass(tmp_path)
    _check(tmp_path, PublicationGateRun(1, "2 failed\n"), 2)

    feedback = _check(tmp_path, _stopped(_REAL_OUTPUT), 3).feedback()

    assert "No line with a result and a time from: Test: RSpec, Test: Python." in feedback


@pytest.mark.parametrize(("seconds", "hung"), [(120.9, False), (1029.0, False), (1031.0, True)])
def test_a_hang_is_suggested_only_far_beyond_the_last_pass(
    tmp_path: Path, seconds: float, hung: bool
) -> None:
    _pass(tmp_path)
    output = f"TIMEOUT: command exceeded {seconds}s limit ({seconds}s elapsed).\n"

    feedback = _check(tmp_path, _stopped(output, seconds=seconds), 2).feedback()

    assert ("may be hung" in feedback) == hung
