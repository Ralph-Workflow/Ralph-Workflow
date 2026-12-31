from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.tools.md_artifact import handle_submit_md_artifact, handle_verify_md_artifact
from ralph.project_policy.markers import CANONICAL_DIR, PORTFOLIO_PATH
from tests._support.typed_accessors import must_dict_list, must_mapping
from tests._tool_artifact_2_helper_mocksession import MockSession
from tests._tool_artifact_2_helper_mockworkspace import MockWorkspace

if TYPE_CHECKING:
    from pathlib import Path

_TYPE = "policy_remediation_analysis_decision"
_HEADER = (
    "## Guard inventory\n\n"
    "| Guard | Owner | Protected outcome | Detected condition | Claim scope | Enforcement "
    "| Retirement trigger |\n|---|---|---|---|---|---|---|\n"
)


def _corpus(root: Path, commands: list[str], control: str = "") -> MockWorkspace:
    rows = "".join(
        f"| Guard {index} | Owner | outcome | condition | scope | {command} | never |\n"
        for index, command in enumerate(commands)
    )
    policy = root / CANONICAL_DIR / "linting-policy.md"
    policy.parent.mkdir(parents=True)
    policy.write_text(_HEADER + rows, encoding="utf-8")
    if control:
        (root / PORTFOLIO_PATH).write_text(
            f'[[controls]]\nid = "c"\nenforcement = "{control}"\n', encoding="utf-8"
        )
    return MockWorkspace(root)


def _decision(criteria: list[str], *, status: str = "completed", verdict: str = "met") -> str:
    items = "".join(
        f"- [PR-{index}] Criterion: {criterion}. Expected observation: its seed fails. "
        f"Verdict: {verdict}. Evidence: seed exited 1. Location: policy.md:3.\n"
        for index, criterion in enumerate(criteria, 1)
    )
    shortfall = "" if status == "completed" else f"\n## What Came Up Short\n\n{items}"
    return (
        f"---\ntype: {_TYPE}\nstatus: {status}\n---\n\n## Summary\n\n- [SUM-1] Judged.\n"
        f"\n## Criterion Verdicts\n\n{items}{shortfall}"
    )


def _missing(workspace: MockWorkspace, content: str) -> list[str]:
    result = handle_verify_md_artifact(
        MockSession(), workspace, {"artifact_type": _TYPE, "content": content}
    )
    payload = must_mapping(json.loads(result.content[0].text))
    diagnostics = must_dict_list(payload["diagnostics"])
    assert {item["rule_id"] for item in diagnostics} <= {"ANALYSIS021"}, diagnostics
    return [str(item["message"]) for item in diagnostics]


def test_an_approval_names_every_missing_guard_in_one_message(tmp_path: Path) -> None:
    workspace = _corpus(
        tmp_path,
        [
            "deterministic: `sh tools/a.sh`",
            "deterministic: make lint",
            "advisory: no tool; review: yearly",
            "deterministic: PROJECT-FACT-UNRESOLVED",
        ],
        control="deterministic: bin/ci",
    )

    (message,) = _missing(workspace, _decision(["guard rail `sh tools/a.sh`"]))

    assert "- `make lint`\n- `bin/ci`" in message
    assert "tools/a.sh" not in message
    assert "advisory" not in message
    assert "PROJECT-FACT" not in message


def test_guards_that_share_a_name_are_all_missing(tmp_path: Path) -> None:
    workspace = _corpus(tmp_path, ["deterministic: sh tools/a.sh", "deterministic: make lint"])
    policy = tmp_path / CANONICAL_DIR / "linting-policy.md"
    policy.write_text(
        policy.read_text(encoding="utf-8").replace("Guard 1", "Guard 0"), encoding="utf-8"
    )
    controls = [
        f'[[controls]]\n{name}enforcement = "deterministic: {command}"\n'
        for name, command in (('id = "c"\n', "bin/ci"), ('id = "c"\n', "bin/e2e"), ("", "bin/x"))
    ]
    (tmp_path / PORTFOLIO_PATH).write_text("\n".join(controls), encoding="utf-8")

    (message,) = _missing(workspace, _decision(["the portfolio"]))

    assert "- `sh tools/a.sh`\n- `make lint`\n- `bin/ci`\n- `bin/e2e`\n- `bin/x`" in message


def test_a_guard_is_not_covered_by_a_longer_command_that_contains_it(tmp_path: Path) -> None:
    longer = ["pytest tests/a.py tests/b.py", "make lint-strict"]
    workspace = _corpus(
        tmp_path, [f"deterministic: {c}" for c in ("pytest tests/a.py", "make lint", *longer)]
    )

    (message,) = _missing(workspace, _decision([f"guard rail `{c}`" for c in longer]))

    assert "- `pytest tests/a.py`\n- `make lint`" in message
    assert "lint-strict" not in message


def test_many_guards_finish_in_one_submission(tmp_path: Path) -> None:
    commands = [f"sh tools/guard_{index}.sh --strict" for index in range(90)]
    workspace = _corpus(tmp_path, [f"deterministic: {command}" for command in commands])
    named = [
        "guard rails " + ", ".join(f"`{command}`" for command in commands[start : start + 30])
        for start in (0, 30, 60)
    ]

    result = handle_submit_md_artifact(
        MockSession(), workspace, {"artifact_type": _TYPE, "content": _decision(named)}
    )

    assert not result.is_error, result


@pytest.mark.parametrize("status", ["request_changes", "failed"])
def test_a_decision_that_is_no_approval_may_name_only_its_shortfalls(
    tmp_path: Path, status: str
) -> None:
    workspace = _corpus(tmp_path, ["deterministic: make lint", "deterministic: bin/ci"])

    decision = _decision(["guard rail `make lint`"], status=status, verdict="not met")

    assert _missing(workspace, decision) == []


def test_a_project_without_a_corpus_may_be_approved(tmp_path: Path) -> None:
    assert _missing(MockWorkspace(tmp_path), _decision(["the portfolio"])) == []
