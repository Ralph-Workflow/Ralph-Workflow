from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from git import Repo

from ralph.pipeline.publication_gate import PublicationGateRun, check_publication_gate
from ralph.policy.loader import cached_default_policy_bundle
from ralph.prompts.materialize import (
    PromptPhaseContext,
    PromptPhaseOptions,
    materialize_prompt_for_phase,
)
from ralph.prompts.types import SessionCapabilities, SessionDrain
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(30)]

_POLICY = "docs/ralph-workflow-policy/verification-policy.md"
_PASSED = "passed (exit code 0) in 65 s"
_NO_RESULT = "Ralph has no confirmed result of the project check `make verify` for the exact tree"


def _commit(root: Path, relative: str, content: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    with Repo(root) as repo:
        repo.index.add([relative])
        repo.index.commit(f"change {relative}")


def _prompt(root: Path, phase: str) -> str:
    policy = cached_default_policy_bundle()
    workspace = FsWorkspace(root)
    workspace.write(".agent/PLAN.md", "# Plan\n")
    workspace.write(".agent/artifacts/plan.md", "# Plan\n")
    path = materialize_prompt_for_phase(
        PromptPhaseContext(
            phase=phase,
            workspace=workspace,
            pipeline_policy=policy.pipeline,
            session_caps=SessionCapabilities.defaults_for_drain(SessionDrain.ANALYSIS),
            workspace_root=root,
        ),
        PromptPhaseOptions(artifacts_policy=policy.artifacts),
    )
    return workspace.read(path)


def test_only_the_analysis_of_the_checked_tree_is_told_that_it_passed(tmp_git_repo: Path) -> None:
    root = tmp_git_repo
    _commit(root, _POLICY, "RALPH-FACT: authoritative_verify_command: `make verify`\n")
    _commit(root, "PROMPT.md", "implement the feature\n")
    green = PublicationGateRun(0, "ok\n", elapsed_seconds=65.0)
    check_publication_gate(root, "HEAD", runner=lambda *_: green)

    told = _prompt(root, "development_analysis")
    assert _PASSED in told
    assert _NO_RESULT not in told
    assert _PASSED not in _prompt(root, "planning_analysis")

    (root / "left.txt").write_text("not committed\n", encoding="utf-8")
    edited = _prompt(root, "development_analysis")
    assert _PASSED not in edited
    assert _NO_RESULT in edited

    _commit(root, "left.txt", "committed\n")
    later = _prompt(root, "development_analysis")
    assert _PASSED not in later
    assert _NO_RESULT in later


@pytest.mark.parametrize("left", ["needed.txt", "README.md"])
def test_a_pass_that_used_an_uncommitted_file_is_not_claimed_later(
    tmp_git_repo: Path, left: str
) -> None:
    root = tmp_git_repo
    _commit(root, _POLICY, "RALPH-FACT: authoritative_verify_command: `make verify`\n")
    _commit(root, "PROMPT.md", "implement the feature\n")
    _commit(root, "README.md", "committed\n")
    (root / left).write_text("not committed\n", encoding="utf-8")

    def passes_with_the_file(*_: object) -> PublicationGateRun:
        found = (root / left).read_text(encoding="utf-8") == "not committed\n"
        return PublicationGateRun(0 if found else 1, "ok\n", elapsed_seconds=65.0)

    result = check_publication_gate(root, "HEAD", runner=passes_with_the_file)
    assert result is not None
    assert result.passed
    if left == "README.md":
        (root / left).write_text("committed\n", encoding="utf-8")
    else:
        (root / left).unlink()

    told = _prompt(root, "development_analysis")
    assert _PASSED not in told
    assert _NO_RESULT in told


def test_a_checkout_that_git_cannot_read_still_gets_its_check(tmp_path: Path) -> None:
    (tmp_path / _POLICY).parent.mkdir(parents=True)
    (tmp_path / _POLICY).write_text(
        "RALPH-FACT: authoritative_verify_command: `make verify`\n", encoding="utf-8"
    )
    green = PublicationGateRun(0, "ok\n", elapsed_seconds=65.0)

    result = check_publication_gate(tmp_path, "HEAD", runner=lambda *_: green)

    assert result is not None
    assert result.passed
    assert not result.checked_exact_tree
