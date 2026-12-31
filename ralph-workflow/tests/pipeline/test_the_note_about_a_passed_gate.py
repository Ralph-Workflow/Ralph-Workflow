from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING, NoReturn

import pytest

from ralph.phases.required_artifacts import retry_hint_path
from ralph.pipeline.gate_passed_since import (
    forget_the_pass_outside_its_phase,
    gate_feedback_follows_the_start,
    gate_passed_since_notice,
)
from ralph.pipeline.publication_gate import (
    PublicationGateRun,
    check_publication_gate,
    last_publication_gate_result,
    publication_gate_feedback,
)
from ralph.policy.loader import cached_default_policy_bundle
from ralph.prompts.developer import prompt_developer_iteration_xml_with_context
from ralph.prompts.developer.developer_prompt_inputs import DeveloperPromptInputs
from ralph.prompts.template_context import TemplateContext
from ralph.prompts.types import SessionCapabilities, SessionDrain
from ralph.workspace.memory import MemoryWorkspace
from tests.scenarios._run_soak import git

if TYPE_CHECKING:
    from pathlib import Path

_POLICY = cached_default_policy_bundle().pipeline


def _check(root: Path, tree: str, exit_code: int) -> None:
    policy = root / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text("RALPH-FACT: authoritative_verify_command: `make verify`\n", encoding="utf-8")
    output = "ok\n" if exit_code == 0 else "FAILED tests/test_app.py::test_old\n"
    run = PublicationGateRun(exit_code, output, elapsed_seconds=42.0)
    check_publication_gate(root, "HEAD", runner=lambda *_: run, tree_of=lambda *_: tree * 40)


def _sent_back(root: Path) -> None:
    _check(root, "a", 0)
    _check(root, "b", 1)
    assert publication_gate_feedback(root, _POLICY, "development_commit") is not None


def _start(root: Path, phase: str = "development", *, exit_code: int | None = None) -> None:
    (root / ".agent" / "tmp").mkdir(parents=True, exist_ok=True)
    with gate_feedback_follows_the_start(root, _POLICY, phase):
        if exit_code is not None:
            _check(root, "c", exit_code)


def test_a_pass_at_the_start_is_told_with_its_tree_and_seconds(tmp_path: Path) -> None:
    _sent_back(tmp_path)

    _start(tmp_path, exit_code=0)

    notice = gate_passed_since_notice(tmp_path, "development")
    assert "`make verify`" in notice
    assert "on tree cccccccccccc in 42 s" in notice
    assert gate_passed_since_notice(tmp_path, "planning") == ""


def test_a_second_restart_in_the_same_phase_keeps_the_note(tmp_path: Path) -> None:
    _sent_back(tmp_path)
    _start(tmp_path, exit_code=0)

    _start(tmp_path)

    assert gate_passed_since_notice(tmp_path, "development")


def test_the_note_ends_with_its_phase(tmp_path: Path) -> None:
    _sent_back(tmp_path)
    _start(tmp_path, exit_code=0)

    forget_the_pass_outside_its_phase(tmp_path, "development")
    assert gate_passed_since_notice(tmp_path, "development")
    forget_the_pass_outside_its_phase(tmp_path, "development_commit_review")

    assert gate_passed_since_notice(tmp_path, "development") == ""


def test_a_start_in_another_phase_ends_the_note(tmp_path: Path) -> None:
    _sent_back(tmp_path)
    _start(tmp_path, exit_code=0)

    _start(tmp_path, "planning")

    assert gate_passed_since_notice(tmp_path, "development") == ""


def test_there_is_no_note_when_the_check_fails_again(tmp_path: Path) -> None:
    _sent_back(tmp_path)

    _start(tmp_path, exit_code=1)

    assert gate_passed_since_notice(tmp_path, "development") == ""


def test_a_later_failure_silences_the_note(tmp_path: Path) -> None:
    _sent_back(tmp_path)
    _start(tmp_path, exit_code=0)

    _check(tmp_path, "d", 1)

    assert gate_passed_since_notice(tmp_path, "development") == ""


def test_there_is_no_note_when_the_check_did_not_run(tmp_path: Path) -> None:
    _sent_back(tmp_path)

    _start(tmp_path)

    assert gate_passed_since_notice(tmp_path, "development") == ""


def test_there_is_no_note_when_nothing_was_sent_back(tmp_path: Path) -> None:
    _check(tmp_path, "a", 0)

    _start(tmp_path, exit_code=0)

    assert gate_passed_since_notice(tmp_path, "development") == ""


@pytest.mark.parametrize("exit_code", [None, 1])
def test_a_pass_after_the_start_is_not_told_as_one_at_the_start(
    tmp_path: Path, exit_code: int | None
) -> None:
    _sent_back(tmp_path)
    _start(tmp_path, exit_code=exit_code)

    _check(tmp_path, "d", 0)

    assert gate_passed_since_notice(tmp_path, "development") == ""


@pytest.mark.parametrize(
    "template",
    [
        "developer_iteration.jinja",
        "developer_iteration_continuation.jinja",
        "developer_iteration_fallback.jinja",
    ],
)
def test_every_development_prompt_carries_the_note(tmp_path: Path, template: str) -> None:
    _sent_back(tmp_path)
    before = _prompt(tmp_path, template)
    _start(tmp_path, exit_code=0)

    notice = gate_passed_since_notice(tmp_path, "development")

    assert notice
    assert "has passed since" not in before
    assert notice in _prompt(tmp_path, template)


def _prompt(root: Path, template: str) -> str:
    return prompt_developer_iteration_xml_with_context(
        TemplateContext.default(),
        DeveloperPromptInputs(prompt_content="Fix the bug", plan_content="1. Fix it"),
        MemoryWorkspace(root=str(root)),
        SessionCapabilities.defaults_for_drain(SessionDrain.DEVELOPMENT),
        template_name=template,
    )


def _old_failure_next_to_a_pass(root: Path, passed_tree: str) -> Path:
    _sent_back(root)
    hint = root / retry_hint_path("development", pipeline_policy=_POLICY)
    old_failure = hint.read_text(encoding="utf-8")
    run = PublicationGateRun(0, "ok\n", elapsed_seconds=42.0)
    check_publication_gate(root, "HEAD", runner=lambda *_: run, tree_of=lambda *_: passed_tree)
    hint.write_text(old_failure, encoding="utf-8")
    return hint


@pytest.mark.parametrize("passed", [False, True])
def test_a_start_goes_on_unchanged_when_git_gives_no_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, passed: bool
) -> None:
    def _no_answer(*_args: object, **_options: object) -> NoReturn:
        raise subprocess.TimeoutExpired("git rev-parse", 30)

    if passed:
        _old_failure_next_to_a_pass(tmp_path, "c" * 40)
    else:
        _sent_back(tmp_path)
    hint = tmp_path / retry_hint_path("development", pipeline_policy=_POLICY)
    before = hint.read_text(encoding="utf-8"), last_publication_gate_result(tmp_path)
    monkeypatch.setattr("ralph.pipeline.publication_gate.run_git", _no_answer)

    _start(tmp_path)

    after = hint.read_text(encoding="utf-8"), last_publication_gate_result(tmp_path)
    assert after == before
    assert gate_passed_since_notice(tmp_path, "development") == ""


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(8)
def test_a_start_removes_an_old_failure_next_to_a_pass_on_the_same_tree(
    tmp_git_repo: Path,
) -> None:
    head_tree = git(tmp_git_repo, "rev-parse", "HEAD^{tree}").strip()
    hint = _old_failure_next_to_a_pass(tmp_git_repo, head_tree)

    _start(tmp_git_repo)

    assert not hint.exists()
    assert head_tree[:12] in gate_passed_since_notice(tmp_git_repo, "development")


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(8)
def test_a_pass_on_another_tree_removes_nothing_at_the_start(tmp_git_repo: Path) -> None:
    hint = _old_failure_next_to_a_pass(tmp_git_repo, "c" * 40)

    _start(tmp_git_repo)

    assert hint.exists()
    assert gate_passed_since_notice(tmp_git_repo, "development") == ""
