from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ralph.pipeline.gate_output import GATE_OUTPUT_PATH, keep_gate_output
from ralph.pipeline.publication_gate import (
    PublicationGateResult,
    PublicationGateRun,
    check_publication_gate,
    publication_gate_record_path,
    red_gate_planning_notice,
)

if TYPE_CHECKING:
    from collections.abc import Callable

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_the_planner_hears_nothing_about_another_tree": "a red result of another tree was dropped without a word; the planner now gets a milder notice that names the state, says it was not checked on the current one and asks to check first, so the test asserts that whole meaning and that no repair is requested; renamed to test_the_planner_hears_that_a_red_result_is_of_another_tree",
    "test_the_planner_hears_that_a_red_result_is_of_another_tree": "new name of test_the_planner_hears_nothing_about_another_tree; see there",
    "test_an_unreadable_tree_never_stops_planning": "what the test protects is that a git error never stops planning; it still calls the notice with a failing lookup, and now asserts that the red result is not dropped but told as not checked on the current state",
}

_TREE = "a" * 40
_PASSES = "\n".join(
    f"test_capture_fails_closed_{index} (suite.CaptureTest.test_error_{index}) ... ok"
    for index in range(300)
)
_FAILED_EARLY = (
    "Checking 40 files\n"
    "app/models/cart.rb needs a frozen literal\n"
    "\x1b[1;31m❌ Style: Ruby failed in 26.42s\x1b[0m\n"
    f"{_PASSES}\n"
    "✅ Policy passed in 30.35s\n"
    "FAILED: gate exited 1. Fix the underlying violation.\n"
)
_UNEXPLAINED = "quiet work\n" * 5


def _declare(root: Path, command: str = "make verify") -> None:
    policy = root / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(f"RALPH-FACT: authoritative_verify_command: `{command}`\n", encoding="utf-8")


def _tree(sha: str) -> Callable[[Path, str], str]:
    return lambda _root, _commit: sha


def _check(
    root: Path, output: str, *, exit_code: int = 1, tree: str = _TREE
) -> PublicationGateResult:
    _declare(root)
    result = check_publication_gate(
        root,
        "HEAD",
        runner=lambda *_args: PublicationGateRun(exit_code=exit_code, output=output),
        tree_of=_tree(tree),
    )
    assert result is not None
    return result


def _kept(root: Path) -> str:
    return (root / GATE_OUTPUT_PATH).read_text(encoding="utf-8")


def test_a_step_that_failed_long_before_the_end_is_named_with_its_lines(tmp_path: Path) -> None:
    feedback = _check(tmp_path, _FAILED_EARLY).feedback()

    before_the_tail = feedback.split("Output tail:")[0]
    assert "Failed steps named in the output: Style: Ruby." in before_the_tail
    assert "app/models/cart.rb needs a frozen literal" in before_the_tail
    assert f"Complete output: `{GATE_OUTPUT_PATH}`" in before_the_tail
    assert "... ok" not in before_the_tail


def test_the_complete_output_is_kept_without_colour_codes(tmp_path: Path) -> None:
    _check(tmp_path, _FAILED_EARLY)

    kept = _kept(tmp_path)
    assert "make verify" in kept.splitlines()[0]
    assert _TREE in kept.splitlines()[0]
    assert "\n❌ Style: Ruby failed in 26.42s\n" in kept
    assert "test_capture_fails_closed_0 " in kept
    assert "test_capture_fails_closed_299 " in kept
    ignore = (tmp_path / GATE_OUTPUT_PATH).with_name(".gitignore")
    assert ignore.read_text(encoding="utf-8") == "*\n"


def test_a_very_long_output_loses_its_middle_and_says_so(tmp_path: Path) -> None:
    keep_gate_output(tmp_path, "heading", "a" * 60 + "é" * 200 + "z" * 60, limit_bytes=100)

    kept = _kept(tmp_path)
    assert kept.startswith("heading\n\n" + "a" * 50 + "\n")
    assert kept.endswith("\n" + "z" * 50)
    assert "420 bytes left out here" in kept


def test_credentials_in_the_output_are_kept_nowhere(tmp_path: Path) -> None:
    token = "ghp_" + "b" * 36
    key = f"-----BEGIN {'PRIVATE'} KEY-----\nMIIBody\n-----END {'PRIVATE'} KEY-----"
    result = _check(tmp_path, f"error: push with {token} refused\n{key}\n")

    record = publication_gate_record_path(tmp_path).read_text(encoding="utf-8")
    for text in (_kept(tmp_path), record, result.feedback()):
        assert token not in text
        assert "MIIBody" not in text
        assert "[redacted: GitHub personal access token]" in text


@pytest.mark.parametrize(
    "line",
    [
        "AssertionError: expected 3, got 4",
        "fatal: could not read the index",
        "command exited with code 7",
        "2 checks: one failed",
        "found style violations",
    ],
)
def test_general_failure_words_are_found(tmp_path: Path, line: str) -> None:
    result = _check(tmp_path, f"{_PASSES}\n{line}\n{_PASSES}\n")

    assert result.failure_digest == line
    assert result.failure_excerpt == line


@pytest.mark.parametrize(
    "line",
    [
        "test_capture_fails_closed (suite.Case.test_error) ... ok",
        "tests/test_x.py::test_error_is_shown[error: 2 failed] PASSED [ 10%]",
        "✅ 3 errors handled",
        "0 errors, no failures",
    ],
)
def test_a_passing_line_is_never_the_reason(tmp_path: Path, line: str) -> None:
    result = _check(tmp_path, f"{line}\n")

    assert result.failure_digest == ""
    assert result.failure_excerpt == ""


def test_an_unexplained_failure_is_admitted_with_the_path(tmp_path: Path) -> None:
    feedback = _check(tmp_path, _UNEXPLAINED).feedback()

    assert "No failure lines were found" in feedback
    assert f"Complete output: `{GATE_OUTPUT_PATH}`" in feedback


def test_an_output_that_cannot_be_kept_does_not_stop_the_gate(tmp_path: Path) -> None:
    (tmp_path / GATE_OUTPUT_PATH).mkdir(parents=True)

    result = _check(tmp_path, _FAILED_EARLY)

    assert result.output_file == ""
    assert "Complete output" not in result.feedback()
    assert "Style: Ruby" in result.feedback()


def test_both_streams_are_kept_in_the_order_they_were_written(tmp_path: Path) -> None:
    _declare(tmp_path, "printf 1; printf 2 >&2; printf 3; exit 1")

    result = check_publication_gate(tmp_path, "HEAD", tree_of=_tree(_TREE))

    assert result is not None
    assert result.output_tail == "123"


def test_the_planner_hears_why_the_gate_is_red_in_a_few_lines(tmp_path: Path) -> None:
    _check(tmp_path, _FAILED_EARLY)

    notice = red_gate_planning_notice(tmp_path, tree_of=_tree(_TREE))

    assert "`make verify` failed (exit 1)" in notice
    assert "Style: Ruby" in notice
    assert GATE_OUTPUT_PATH in notice
    assert len(notice.splitlines()) <= 8


def _assert_milder_notice(notice: str) -> None:
    assert "## THE VERIFY COMMAND WAS RED ON ANOTHER STATE" in notice
    assert f"on an earlier state that is no longer in the history (tree {_TREE[:12]})" in notice
    assert "Check first: run the steps named here once on their own" in notice
    assert "Plan the repair as an early unit" not in notice


def test_the_planner_hears_that_a_red_result_is_of_another_tree(tmp_path: Path) -> None:
    _check(tmp_path, "3 passed\n", exit_code=0, tree="c" * 40)
    _check(tmp_path, _FAILED_EARLY)

    notice = red_gate_planning_notice(tmp_path, tree_of=_tree("b" * 40))

    _assert_milder_notice(notice)
    assert "It was not checked on the current state. " in notice


def test_the_planner_hears_nothing_once_the_gate_passed(tmp_path: Path) -> None:
    _check(tmp_path, _FAILED_EARLY)
    _check(tmp_path, "3 passed\n", exit_code=0, tree="b" * 40)

    assert red_gate_planning_notice(tmp_path, tree_of=_tree("b" * 40)) == ""


def test_an_unreadable_tree_never_stops_planning(tmp_path: Path) -> None:
    _check(tmp_path, "3 passed\n", exit_code=0, tree="c" * 40)
    _check(tmp_path, _FAILED_EARLY)

    def refuse(_root: Path, _commit: str) -> str:
        raise RuntimeError("git is busy")

    notice = red_gate_planning_notice(tmp_path, tree_of=refuse)

    _assert_milder_notice(notice)
    assert "not checked on the current state: the current state could not be read." in notice


def test_a_record_of_an_older_version_still_reaches_the_planner(tmp_path: Path) -> None:
    _check(tmp_path, _FAILED_EARLY)
    path = publication_gate_record_path(tmp_path)
    record = json.loads(path.read_text(encoding="utf-8"))
    del record["failure_excerpt"], record["output_file"]
    path.write_text(json.dumps(record), encoding="utf-8")

    notice = red_gate_planning_notice(tmp_path, tree_of=_tree(_TREE))

    assert "Style: Ruby" in notice
    assert "Complete output" not in notice
