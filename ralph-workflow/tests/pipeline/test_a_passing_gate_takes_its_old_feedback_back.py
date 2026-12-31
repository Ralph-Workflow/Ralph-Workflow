from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.phases.required_artifacts import retry_hint_path
from ralph.pipeline.publication_gate import (
    PublicationGateRun,
    check_publication_gate,
    last_publication_gate_result,
    publication_gate_feedback,
    renew_publication_gate_feedback,
)
from ralph.policy.loader import cached_default_policy_bundle
from tests.scenarios._run_soak import git

if TYPE_CHECKING:
    from pathlib import Path

_FAILED = "FAILED tests/test_app.py::test_old\n"


def _check(root: Path, tree: str, exit_code: int, output: str) -> None:
    policy = root / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text("RALPH-FACT: authoritative_verify_command: `make verify`\n", encoding="utf-8")
    run = PublicationGateRun(exit_code, output)
    check_publication_gate(root, "HEAD", runner=lambda *_: run, tree_of=lambda *_: tree * 40)


def _hint_after_a_red_run(root: Path) -> Path:
    policy = cached_default_policy_bundle().pipeline
    _check(root, "a", 0, "ok\n")
    _check(root, "b", 1, _FAILED)
    assert publication_gate_feedback(root, policy, "development_commit") is not None
    hint = root / retry_hint_path("development", pipeline_policy=policy)
    assert _FAILED.strip() in hint.read_text(encoding="utf-8")
    return hint


def test_a_pass_removes_the_failure_that_the_gate_left(tmp_path: Path) -> None:
    hint = _hint_after_a_red_run(tmp_path)

    _check(tmp_path, "c", 0, "ok\n")

    assert not hint.exists()


@pytest.mark.parametrize(("exit_code", "output"), [(1, _FAILED), (-15, "building\n")])
def test_a_run_that_did_not_pass_keeps_it(tmp_path: Path, exit_code: int, output: str) -> None:
    hint = _hint_after_a_red_run(tmp_path)

    _check(tmp_path, "c", exit_code, output)

    assert hint.exists()


def test_a_pass_leaves_the_error_of_another_check_alone(tmp_path: Path) -> None:
    hint = _hint_after_a_red_run(tmp_path)
    hint.write_text("VALIDATION FAILURE: Publication gate `x` is no heading\n", encoding="utf-8")

    _check(tmp_path, "c", 0, "ok\n")

    assert hint.read_text(encoding="utf-8").startswith("VALIDATION FAILURE")
    record = last_publication_gate_result(tmp_path)
    assert record is not None
    assert record.passed


def test_a_failure_that_cannot_be_removed_does_not_undo_the_pass(tmp_path: Path) -> None:
    hint = _hint_after_a_red_run(tmp_path)
    hint.parent.chmod(0o500)
    try:
        _check(tmp_path, "c", 0, "ok\n")
    finally:
        hint.parent.chmod(0o700)

    record = last_publication_gate_result(tmp_path)
    assert record is not None
    assert record.passed


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(8)
def test_a_renewed_failure_keeps_the_number_of_its_round(tmp_git_repo: Path) -> None:
    hint = _hint_after_a_red_run(tmp_git_repo)
    head_tree = git(tmp_git_repo, "rev-parse", "HEAD^{tree}").strip()
    slow = PublicationGateRun(124, "building\n", timed_out=True)
    check_publication_gate(
        tmp_git_repo, "HEAD", runner=lambda *_: slow, tree_of=lambda *_: head_tree
    )

    renew_publication_gate_feedback(tmp_git_repo)

    text = hint.read_text(encoding="utf-8")
    assert _FAILED.strip() not in text.split("Output tail:")[-1]
    assert "This is round 1 of" in text
