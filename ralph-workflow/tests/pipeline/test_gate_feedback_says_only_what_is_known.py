from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from ralph.pipeline.publication_gate import check_publication_gate, last_publication_gate_result
from ralph.pipeline.publication_gate_run import PublicationGateRun

if TYPE_CHECKING:
    from pathlib import Path

_OWN_LIMIT_OUTPUT = (
    "bin/setup:8:in 'Kernel#system': Command failed with exit 1: bin/rails (RuntimeError)\n"
    'error: script "lint:python" exited with code 1\n'
    'error: script "test:slow" exited with code 124\n'
    "TIMEOUT: command exceeded 120.0s limit (120.14s elapsed).\n"
)


def _declare(root: Path, command: str = "make verify") -> None:
    policy = root / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(f"RALPH-FACT: authoritative_verify_command: `{command}`\n", encoding="utf-8")


def _run(root: Path, tree: str, run: PublicationGateRun) -> str:
    result = check_publication_gate(
        root, "HEAD", runner=lambda *_args: run, tree_of=lambda *_args: tree
    )
    assert result is not None
    assert last_publication_gate_result(root) == result
    return result.feedback()


def _stopped(output: str, seconds: float) -> PublicationGateRun:
    return PublicationGateRun(exit_code=124, output=output, timed_out=True, elapsed_seconds=seconds)


def _passed(seconds: float) -> PublicationGateRun:
    return PublicationGateRun(exit_code=0, output="ok", elapsed_seconds=seconds)


def test_a_limit_inside_the_gate_command_is_not_called_a_hang(tmp_path: Path) -> None:
    _declare(tmp_path)

    feedback = _run(tmp_path, "t1", _stopped(_OWN_LIMIT_OUTPUT, 120.4))

    assert "exit 124" in feedback
    assert "after 120s" in feedback
    assert "Ralph's limit of 1800s was not reached" in feedback
    assert "Failed steps named in the output: bin/rails, lint:python." in feedback
    assert "hung" not in feedback
    assert "passing" not in feedback


def test_a_gate_stopped_by_ralph_names_that_limit(tmp_path: Path) -> None:
    _declare(tmp_path)

    feedback = _run(tmp_path, "t1", _stopped("still running", 1801.2))

    assert "was stopped by Ralph's limit of 1800s after 1801s" in feedback
    assert "hung" not in feedback
    assert "Fix the failures below" not in feedback


def test_a_hang_is_suggested_only_against_a_known_passing_time(tmp_path: Path) -> None:
    _declare(tmp_path)
    _run(tmp_path, "t1", _passed(26.0))

    feedback = _run(tmp_path, "t2", _stopped("still running", 300.5))

    assert "last passing run took 26s" in feedback
    assert "may be hung" in feedback


def test_a_failed_step_is_named_instead_of_a_hang(tmp_path: Path) -> None:
    _declare(tmp_path)
    _run(tmp_path, "t1", _passed(26.0))

    feedback = _run(tmp_path, "t2", _stopped("[verify] FAILED: ruff check\n", 300.5))

    assert "Failed steps named in the output: ruff check." in feedback
    assert "hung" not in feedback


def test_the_passing_time_of_another_command_is_not_compared(tmp_path: Path) -> None:
    _declare(tmp_path, "make quick")
    _run(tmp_path, "t1", _passed(26.0))
    _declare(tmp_path)

    assert "hung" not in _run(tmp_path, "t2", _stopped("still running", 300.5))


def test_a_run_shorter_than_the_passing_time_is_not_called_a_hang(tmp_path: Path) -> None:
    _declare(tmp_path)
    _run(tmp_path, "t1", _passed(200.0))

    assert "hung" not in _run(tmp_path, "t2", _stopped("still running", 120.4))


def test_the_start_line_calls_the_limit_a_limit(tmp_path: Path) -> None:
    _declare(tmp_path)
    lines: list[str] = []

    def keep(message: object) -> None:
        lines.append(str(message))

    sink = logger.add(keep, level="INFO")
    try:
        _run(tmp_path, "t1", _passed(1.0))
    finally:
        logger.remove(sink)

    started = next(line for line in lines if "Running the publication gate" in line)
    assert "time limit: 1800s" in started
    assert "stopped" not in started
