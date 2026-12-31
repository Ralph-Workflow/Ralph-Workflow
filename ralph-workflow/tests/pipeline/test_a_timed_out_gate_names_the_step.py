from __future__ import annotations

from pathlib import Path

import pytest

from ralph.pipeline.publication_gate import (
    PublicationGateResult,
    PublicationGateRun,
    check_publication_gate,
)

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_timeout_alone_is_still_not_a_correctness_failure": (
        "operator decision: once the verify command has passed in a checkout, every red run goes "
        "back to development and no text in the output clears it, so time_only is removed"
    ),
}

_PROGRESS = "\n".join(f"  step {index} of the scenario" for index in range(40))


def _declare(root: Path) -> None:
    policy = root / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(
        "# Verification policy\n\nRALPH-FACT: authoritative_verify_command: `make verify`\n",
        encoding="utf-8",
    )


def _check(root: Path, output: str, *, exit_code: int = 124) -> PublicationGateResult:
    _declare(root)

    def _run(command: str, cwd: Path, timeout_seconds: float) -> PublicationGateRun:
        del command, cwd, timeout_seconds
        return PublicationGateRun(
            exit_code=exit_code, output=f"{_PROGRESS}\n{output}\n", timed_out=exit_code == 124
        )

    result = check_publication_gate(root, "HEAD", runner=_run, tree_of=lambda _r, _s: "a" * 40)
    assert result is not None
    return result


@pytest.mark.parametrize(
    "line",
    [
        "TIMEOUT: command exceeded 60.0s limit (60.21s elapsed).",
        "❌ Unit tests failed in 60.30s",
        "✗ lint",
        "✖ 3 problems",
        "\u00d7 suite",
        "unit-tests timed out after 60 seconds",
        "the build exceeded its 5 min budget",
    ],
)
def test_the_line_that_names_the_trouble_is_in_the_summary(tmp_path: Path, line: str) -> None:
    result = _check(tmp_path, line)
    assert result.failure_digest == line
    assert "No failure lines were found" not in result.feedback()


def test_the_failed_step_is_named_and_the_task_is_about_time(tmp_path: Path) -> None:
    feedback = _check(
        tmp_path,
        "TIMEOUT: command exceeded 60.0s limit (60.21s elapsed).\n❌ Unit tests failed in 60.30s",
    ).feedback()
    assert "Failed steps named in the output: Unit tests." in feedback
    assert "why the gate did not finish in time" in feedback


def test_a_timeout_alone_is_still_not_a_correctness_failure(tmp_path: Path) -> None:
    result = _check(
        tmp_path, "[DEADLINE REACHED]\nTIMEOUT: command exceeded 60.0s limit", exit_code=3
    )
    assert not result.passed
    assert result.only_time_failed


@pytest.mark.parametrize(
    "line",
    [
        "timeout 60 make test",
        "✓ retries after a request timed out after 3 s",
        "✅ Lint passed in 2s",
    ],
)
def test_ordinary_lines_are_not_failure_lines(tmp_path: Path, line: str) -> None:
    assert _check(tmp_path, line).failure_digest == ""
