from __future__ import annotations

import sys

from ralph.project_policy import analysis, evidence, remediation
from ralph.project_policy.markers import CANONICAL_DIR, PORTFOLIO_PATH
from ralph.project_policy.models import PolicyFinding
from ralph.project_policy.starters import PORTFOLIO_STARTER_NAME, read_starter
from ralph.workspace.memory import MemoryWorkspace
from tests.project_policy.policy_corpus import stack

_DOC = "verification-policy.md"
_PATH = f"{CANONICAL_DIR}{_DOC}"
_RESOLVED = ("deterministic: PROJECT-FACT-UNRESOLVED", "deterministic: sh tools/audit.sh")
_REQUIRED = (
    "no process, temporary directory, browser profile, container, or file watch survives a gate run"
)
_NARROWED = "no process survives a gate run"


def _policy(name: str = _DOC) -> str:
    return read_starter(name).replace(*_RESOLVED)


def _prompt(workspace: MemoryWorkspace) -> str:
    prompts: list[str] = []

    def _invoke(*, prompt_path: str, **_options: object) -> bool:
        prompts.append(workspace.read(prompt_path))
        return True

    analysis.run_analysis_phase(workspace, stack(), invoke_agent=_invoke)
    return prompts[0]


def _workspace(path: str, content: str) -> MemoryWorkspace:
    workspace = MemoryWorkspace()
    workspace.write(path, content)
    return workspace


def test_the_analysis_is_given_the_requirement_a_project_reworded() -> None:
    prompt = _prompt(_workspace(_PATH, _policy().replace(_REQUIRED, _NARROWED)))

    assert f'"Gate leaves nothing running": "{_REQUIRED}"' in prompt
    assert "may keep its own wording" in prompt
    assert '"Bounded run budget"' not in prompt


def test_a_row_the_project_removed_is_given_to_the_analysis() -> None:
    kept = "\n".join(
        line for line in _policy().splitlines() if "| Gate leaves nothing running |" not in line
    )

    prompt = _prompt(_workspace(_PATH, kept))

    assert f'"Gate leaves nothing running" (no such row): "{_REQUIRED}"' in prompt


def test_unchanged_and_reflowed_requirements_add_nothing_to_the_prompt() -> None:
    reflowed = _policy().replace(_REQUIRED, _REQUIRED.replace("a gate run", "a  gate run"))

    assert "## Requirements the project reworded" not in _prompt(_workspace(_PATH, reflowed))


def test_an_advisory_row_is_not_judged_against_the_requirement() -> None:
    advisory = "advisory: no tool observes it; review: every gate change"
    policy = "\n".join(
        line.replace(_RESOLVED[1], advisory) if "| Gate leaves nothing running |" in line else line
        for line in _policy().replace(_REQUIRED, _NARROWED).splitlines()
    )

    assert "Gate leaves nothing running" not in _prompt(_workspace(_PATH, policy))


def test_a_reworded_portfolio_control_is_given_to_the_analysis() -> None:
    required = "Material behavior claims are proven through public surfaces"
    portfolio = read_starter(PORTFOLIO_STARTER_NAME).replace(required, "The suite runs in time")

    prompt = _prompt(_workspace(PORTFOLIO_PATH, portfolio.replace(*_RESOLVED)))

    assert f'"public-behavior": "{required}"' in prompt


def test_an_unreadable_portfolio_adds_nothing() -> None:
    prompt = _prompt(_workspace(PORTFOLIO_PATH, "not = [toml"))

    assert "## Requirements the project reworded" not in prompt


def test_the_analysis_is_given_the_hash_and_no_way_into_the_installation() -> None:
    workspace = _workspace(_PATH, _policy())

    prompt = _prompt(workspace)

    assert evidence.evidence_signature(workspace, stack()) in prompt
    assert sys.executable not in prompt
    assert "ralph.project_policy" not in prompt
    assert "never open Ralph Workflow's own installation" in prompt


def test_remediation_checks_readiness_without_seeing_the_installation() -> None:
    workspace = MemoryWorkspace()
    finding = PolicyFinding(
        requirement_id="RWP-X", path=_PATH, missing_evidence="x", required_outcome="y"
    )
    prompts: list[str] = []

    def _invoke(*, prompt_path: str, **_options: object) -> bool:
        prompts.append(workspace.read(prompt_path))
        return True

    remediation.run_remediation_phase(workspace, stack(), [finding], invoke_agent=_invoke)

    assert "sh .agent/tmp/policy-check" in prompts[0]
    assert sys.executable not in prompts[0]
    assert "never open Ralph Workflow's own installation" in prompts[0]
    assert sys.executable in workspace.read(".agent/tmp/policy-check")
