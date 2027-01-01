from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from ralph.pipeline.gate_analysis_notice import gate_notice_for_analysis
from ralph.pipeline.publication_gate import (
    PublicationGateRun,
    check_publication_gate,
    last_publication_gate_result,
    publication_gate_record_path,
)

if TYPE_CHECKING:
    from pathlib import Path

_TREE = "c" * 40
_GREEN = "ok\n"
_GREEN_WITH_THE_WORD_ERROR = (
    "Errors: 0\n"
    'Then the review error should be exactly "The review diagnostics are invalid."\n'
    "And the character page announces the failed upload\n"
)
_RED = "[verify] FAILED: make lint\n"
_ONLY_TIME = "Tests exceeded its 60 second timeout\n❌ Tests failed in 60.2s\n"
_UNCLEAR = "✅ Lint passed in 3s\n✅ Tests passed in 30s\nbye\n"
_NO_RESULT = "Ralph has no confirmed result of the project check `make verify` for the exact tree"
_EVIDENCE = "evidence that the check passes on this tree"
_CUT_OFF_REPEAT = "cut off by a time limit, that alone is no reason for request_changes"


def _declare(root: Path, command: str = "make verify") -> None:
    policy = root / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(f"RALPH-FACT: authoritative_verify_command: `{command}`\n", encoding="utf-8")


def _checked(
    root: Path,
    exit_code: int,
    output: str,
    *,
    tree: str = _TREE,
    timed_out: bool = False,
    exact: tuple[bool, bool] = (True, True),
) -> float:
    _declare(root)
    run = PublicationGateRun(exit_code, output, timed_out=timed_out, elapsed_seconds=65.0)
    before_and_after = iter(exact)
    check_publication_gate(
        root,
        "HEAD",
        runner=lambda *_: run,
        tree_of=lambda *_: tree,
        holds_tree=lambda *_: next(before_and_after),
    )
    result = last_publication_gate_result(root)
    assert result is not None
    return result.finished_at


def _notice(root: Path, *, tree: str = _TREE, now: float = 0.0) -> str:
    return gate_notice_for_analysis(
        root, holds_tree=lambda _, checked: checked == tree, now=lambda: now
    )


def test_a_green_check_is_evidence_and_need_not_be_repeated(tmp_path: Path) -> None:
    finished = _checked(tmp_path, 0, _GREEN)

    notice = _notice(tmp_path, now=finished + 180)

    assert "`make verify` itself on tree cccccccccccc" in notice
    assert "passed (exit code 0) in 65 s" in notice
    assert "3 min before this prompt was written" in notice
    assert "output.log" in notice
    assert _EVIDENCE in notice
    assert "Do not repeat the full command" in notice
    assert _CUT_OFF_REPEAT in notice
    assert "a failed assertion still is" in notice


def test_a_green_check_that_prints_the_word_error_names_no_failure(tmp_path: Path) -> None:
    _checked(tmp_path, 0, _GREEN_WITH_THE_WORD_ERROR)

    result = last_publication_gate_result(tmp_path)
    assert result is not None
    assert result.passed
    assert result.failure_digest == ""

    notice = _notice(tmp_path)
    assert "passed (exit code 0)" in notice
    assert "Errors: 0" not in notice
    assert "review error" not in notice
    assert "failed upload" not in notice


def test_a_digest_in_an_older_green_record_is_not_shown(tmp_path: Path) -> None:
    _checked(tmp_path, 0, _GREEN)
    record = publication_gate_record_path(tmp_path)
    fields: dict[str, object] = json.loads(record.read_text(encoding="utf-8"))
    fields["failure_digest"] = _GREEN_WITH_THE_WORD_ERROR
    record.write_text(json.dumps(fields), encoding="utf-8")

    notice = _notice(tmp_path)

    assert "passed (exit code 0)" in notice
    assert "Errors: 0" not in notice
    assert "failed upload" not in notice


def test_a_red_check_is_not_softened(tmp_path: Path) -> None:
    _checked(tmp_path, 1, _RED)

    notice = _notice(tmp_path)

    assert "failed (exit code 1) in 65 s" in notice
    assert "- failed step: make lint" in notice
    assert _EVIDENCE not in notice
    assert "no reason for request_changes" not in notice


def test_failures_are_called_possibly_older_only_until_the_first_pass(tmp_path: Path) -> None:
    _checked(tmp_path, 1, _RED)
    first = _notice(tmp_path)
    assert "has not passed in this checkout before" in first
    assert "mass clean-up" not in first

    _checked(tmp_path, 0, _GREEN, tree="a" * 40)
    _checked(tmp_path, 1, _RED)

    notice = _notice(tmp_path)
    assert "failed (exit code 1)" in notice
    assert "has not passed in this checkout before" not in notice


def test_only_the_steps_that_were_cut_off_are_to_be_run_again(tmp_path: Path) -> None:
    _checked(tmp_path, 1, _ONLY_TIME)
    record = publication_gate_record_path(tmp_path)
    fields: dict[str, object] = json.loads(record.read_text(encoding="utf-8"))
    fields |= {"steps_cut_off": ["Test: Python"], "scenarios_ended_by_the_stop": 2}
    record.write_text(json.dumps(fields), encoding="utf-8")

    notice = _notice(tmp_path)

    assert "Steps cut off at their limit: Test: Python." in notice
    assert "2 scenarios counted as failed were ended by a stop signal" in notice
    assert "run each step that was cut off once on its own" in notice


def test_a_check_that_only_ran_out_of_time_is_neither_green_nor_red(tmp_path: Path) -> None:
    _checked(tmp_path, 1, _ONLY_TIME)
    result = last_publication_gate_result(tmp_path)
    assert result is not None
    assert result.only_time_failed

    notice = _notice(tmp_path)

    assert "did not finish (exit code 1)" in notice
    assert "neither a pass nor a failed check" in notice
    assert "a check that was cut off may still hold a failure" in notice
    assert "failed (exit code" not in notice
    assert _EVIDENCE not in notice


def test_a_run_that_ended_by_itself_without_a_clear_reason_did_not_pass(tmp_path: Path) -> None:
    _checked(tmp_path, 1, _UNCLEAR)
    result = last_publication_gate_result(tmp_path)
    assert result is not None
    assert result.unproven

    notice = _notice(tmp_path)

    assert "It did not pass (exit code 1)" in notice
    assert "cannot tell from its output whether a check failed" in notice
    assert "did not finish" not in notice
    assert "neither a pass nor a failed check" not in notice


def test_an_unproven_run_that_ralph_stopped_did_not_finish(tmp_path: Path) -> None:
    _checked(tmp_path, 124, _UNCLEAR, timed_out=True)
    record = publication_gate_record_path(tmp_path)
    fields: dict[str, object] = json.loads(record.read_text(encoding="utf-8"))
    record.write_text(
        json.dumps(fields | {"only_time_failed": False, "unproven": True}), encoding="utf-8"
    )

    notice = _notice(tmp_path)

    assert "It did not finish (exit code 124)" in notice
    assert "cannot tell from its output whether a check failed" in notice


def test_a_failure_without_a_step_name_is_quoted_from_the_output(tmp_path: Path) -> None:
    _checked(tmp_path, 1, "FAILED tests/test_a.py::test_one - assert 1 == 2\n")

    notice = _notice(tmp_path)

    assert "failed (exit code 1)" in notice
    assert "tests/test_a.py::test_one" in notice


@pytest.mark.parametrize("exact", [(False, True), (True, False), (False, False)])
@pytest.mark.parametrize(("exit_code", "output"), [(0, _GREEN), (1, _RED)])
def test_a_check_of_files_that_were_not_exactly_the_commit_is_no_result(
    tmp_path: Path, exact: tuple[bool, bool], exit_code: int, output: str
) -> None:
    _checked(tmp_path, exit_code, output, exact=exact)

    notice = _notice(tmp_path)

    assert _NO_RESULT in notice
    assert "exit code" not in notice


def test_an_older_record_that_does_not_say_what_was_checked_is_no_result(tmp_path: Path) -> None:
    _checked(tmp_path, 0, _GREEN)
    record = publication_gate_record_path(tmp_path)
    fields: dict[str, object] = json.loads(record.read_text(encoding="utf-8"))
    del fields["checked_exact_tree"]
    record.write_text(json.dumps(fields), encoding="utf-8")

    assert _NO_RESULT in _notice(tmp_path)


def test_a_check_of_another_tree_is_no_result_for_this_one(tmp_path: Path) -> None:
    _checked(tmp_path, 0, _GREEN)

    notice = _notice(tmp_path, tree="d" * 40)

    assert _NO_RESULT in notice
    assert "passed" not in notice


def test_a_check_of_another_command_is_no_result(tmp_path: Path) -> None:
    _checked(tmp_path, 0, _GREEN)
    _declare(tmp_path, "make check")

    notice = _notice(tmp_path)

    assert "no confirmed result of the project check `make check`" in notice
    assert "passed" not in notice


@pytest.mark.parametrize(("exit_code", "output"), [(127, "sh: 1: make: not found\n"), (-15, "")])
def test_a_command_that_never_started_or_was_stopped_from_outside_is_no_result(
    tmp_path: Path, exit_code: int, output: str
) -> None:
    _checked(tmp_path, exit_code, output)

    assert _NO_RESULT in _notice(tmp_path)


def test_an_unreadable_or_missing_record_claims_nothing(tmp_path: Path) -> None:
    _declare(tmp_path)
    assert _notice(tmp_path) == ""

    record = publication_gate_record_path(tmp_path)
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text("{not json", encoding="utf-8")

    assert _notice(tmp_path) == ""


@pytest.mark.parametrize("offset", [-60.0, None])
def test_an_unknown_time_is_left_out(tmp_path: Path, offset: float | None) -> None:
    finished = _checked(tmp_path, 0, _GREEN)
    if offset is None:
        record = publication_gate_record_path(tmp_path)
        record.write_text(
            record.read_text(encoding="utf-8").replace('"finished_at"', '"unknown"'),
            encoding="utf-8",
        )

    notice = _notice(tmp_path, now=finished + (offset or 180))

    assert "passed (exit code 0)" in notice
    assert "before this prompt was written" not in notice
