from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from ralph.project_policy import check, remediation
from ralph.project_policy.models import PolicyFinding
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from pathlib import Path

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_the_remediation_prompt_names_this_engines_readiness_check": (
        "the interpreter path in the prompt led agents to read the installation; the prompt now "
        "names a launcher, and test_the_readiness_check_reports_findings_and_fails runs it"
    ),
}

_FINDING = PolicyFinding(
    requirement_id="RWP-PROTECTED-RULE:clean-code-policy.md",
    path="docs/ralph-workflow-policy/clean-code-policy.md",
    missing_evidence="drops a protected rule",
    required_outcome="restore it",
)


def test_the_remediation_prompt_names_this_engines_readiness_check() -> None:
    prompt = remediation.render_remediation_prompt([_FINDING])

    assert check.READINESS_CHECK_COMMAND in prompt
    assert "never another installed Ralph Workflow" in prompt


@pytest.mark.subprocess_e2e
@pytest.mark.timeout_seconds(30)
def test_the_readiness_check_reports_findings_and_fails(tmp_path: Path) -> None:
    check.write_check_launcher(FsWorkspace(tmp_path))

    result = subprocess.run(
        check.READINESS_CHECK_COMMAND.split(),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1
    assert "RWP-" in result.stdout
    assert "; expected: " in result.stdout


def test_remediation_test_runner_commands_must_name_their_tests() -> None:
    prompt = remediation.render_remediation_prompt([_FINDING])

    assert "A test runner invoked without naming the files or tests to run" in prompt
    assert "names the specific test files or test IDs" in prompt
