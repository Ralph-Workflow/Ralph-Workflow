from __future__ import annotations

import json
from importlib import import_module
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.artifacts.format_docs import load_bundled_example
from ralph.mcp.artifacts.markdown import Diagnostic, parse_and_validate
from ralph.mcp.artifacts.markdown.registry import get_spec
from ralph.mcp.tools.md_artifact import (
    handle_edit_md_artifact,
    handle_get_md_draft,
    handle_stage_md_artifact,
    handle_submit_md_artifact,
    handle_verify_md_artifact,
)
from tests._artifact_format_docs_mock_session import planning_session
from tests._artifact_format_docs_mock_workspace import MockWorkspace
from tests._support.typed_accessors import must_dict_list

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.mcp.tools.coordination import ToolResult

import_module("ralph.mcp.artifacts.markdown.specs")

_FIRST_ATTEMPT = """---
type: design_verdict
---

## Capture Provenance

run_id: 2026-12-30-review
target: /items/item_1/review
before_id: be486326ad0a02dda2233767405f24255d833b659f91ea494436b5e5ad295bd1
after_id: 8fb820790442dfd4579d229672a5d21d4dda9585ccdf87da698ab711665a7dbd
cell_ids: cap-001,cap-002

## Design Intent

- [I-1] Unaccepted candidates never replace the accepted item.

## Verdict

- [V-1] pass | The accepted item and the candidate stay visibly distinct (cap-001, cap-002).

## Findings

- [F-1] cap-001 | 1060,200,360,68 | hierarchy | info | The accepted row carries the selected card.
- [F-2] cap-002 | 1060,285,360,65 | hierarchy | info | The candidate row carries the selected card.
"""
_HANDLE = "ralph://media/11111111-1111-1111-1111-111111111111"
_ALL_ACTIVE_RUN_FIELDS = ["DV010", "DV011", "DV012", "DV012"]


def _diagnostics(result: ToolResult) -> list[dict[str, object]]:
    payload = json.loads(result.content[0].text or "{}")
    return must_dict_list(payload["diagnostics"])


def _submit(tmp_path: Path, content: str) -> ToolResult:
    return handle_submit_md_artifact(
        planning_session(),
        MockWorkspace(tmp_path),
        {"artifact_type": "design_verdict", "content": content},
    )


def _errors(artifact_type: str, content: str) -> list[Diagnostic]:
    return parse_and_validate(content, get_spec(artifact_type))[1]


def test_one_refusal_names_every_missing_active_run_field_with_a_line_to_write(
    tmp_path: Path,
) -> None:
    result = _submit(tmp_path, _FIRST_ATTEMPT)

    assert result.is_error
    found = _diagnostics(result)
    assert [item["rule_id"] for item in found] == _ALL_ACTIVE_RUN_FIELDS
    for item, line in zip(
        found,
        ("judgement_tier: on-demand", "verdict_id: ", "before_handles: ", "after_handles: "),
        strict=True,
    ):
        assert f"`{line}" in str(item["message"])
    assert found[0]["section"] is None
    assert {item["section"] for item in found[1:]} == {"Capture Provenance"}


def test_adding_exactly_the_named_fields_is_accepted(tmp_path: Path) -> None:
    _submit(tmp_path, _FIRST_ATTEMPT)

    result = handle_edit_md_artifact(
        planning_session(),
        MockWorkspace(tmp_path),
        {
            "artifact_type": "design_verdict",
            "edits": [
                {
                    "oldText": "type: design_verdict\n",
                    "newText": "type: design_verdict\njudgement_tier: on-demand\n",
                },
                {
                    "oldText": "cell_ids: cap-001,cap-002\n",
                    "newText": "cell_ids: cap-001,cap-002\nverdict_id: verdict-001\n"
                    f"before_handles: {_HANDLE}\nafter_handles: {_HANDLE}\n",
                },
            ],
        },
    )

    assert not result.is_error, _diagnostics(result)


def test_a_document_fault_does_not_hide_the_missing_active_run_fields(tmp_path: Path) -> None:
    broken = _FIRST_ATTEMPT.replace("1060,285,360,65", "top-left")

    found = [item["rule_id"] for item in _diagnostics(_submit(tmp_path, broken))]

    assert found == ["DV004", *_ALL_ACTIVE_RUN_FIELDS]


def test_every_way_to_look_at_a_draft_reports_the_same_errors(tmp_path: Path) -> None:
    params: dict[str, object] = {"artifact_type": "design_verdict", "content": _FIRST_ATTEMPT}
    session, workspace = planning_session(), MockWorkspace(tmp_path)

    replies = [
        handle_verify_md_artifact(session, workspace, params),
        handle_stage_md_artifact(session, workspace, params),
        handle_get_md_draft(session, workspace, {"artifact_type": "design_verdict"}),
    ]

    for reply in replies:
        assert [item["rule_id"] for item in _diagnostics(reply)] == _ALL_ACTIVE_RUN_FIELDS


def test_reading_an_absent_draft_reports_no_active_run_errors(tmp_path: Path) -> None:
    result = handle_get_md_draft(
        planning_session(), MockWorkspace(tmp_path), {"artifact_type": "design_verdict"}
    )

    assert not {"DV010", "DV011", "DV012"} & {str(item["rule_id"]) for item in _diagnostics(result)}


def test_the_design_verdict_example_carries_every_field_a_submission_needs(
    tmp_path: Path,
) -> None:
    example = load_bundled_example("design_verdict")
    assert example is not None

    result = _submit(tmp_path, example)

    assert not result.is_error, _diagnostics(result)


def test_every_faulty_provenance_field_is_reported_together() -> None:
    text = (
        _FIRST_ATTEMPT.replace("target: /items/item_1/review\n", "")
        .replace("cell_ids: cap-001,cap-002", "cell_ids: ,\nbefore_handles: shots/before.png")
        .replace("[V-1] pass |", "[V-1] maybe |")
    )

    messages = [item.message for item in _errors("design_verdict", text)]

    for expected in ("target: ", "cell_ids: ", "shots/before.png", "status | summary"):
        assert any(expected in message for message in messages), (expected, messages)


def test_a_missing_section_does_not_hide_a_faulty_finding() -> None:
    text = _FIRST_ATTEMPT.replace("1060,200,360,68", "top").replace(
        "## Design Intent\n\n- [I-1] Unaccepted candidates never replace the accepted item.\n", ""
    )

    assert {item.rule_id for item in _errors("design_verdict", text)} == {"SPEC008", "DV004"}


@pytest.mark.parametrize(
    ("artifact_type", "text", "lines"),
    [
        (
            "commit_review",
            "---\ntype: commit_review\nverdict: approve\ntree_sha: " + "a" * 40 + "\n---\n"
            "## Actions\n- [A-1] delete_file\n- [A-2] delete_file | notes.txt\n- [A-3] ignore\n",
            [7, 9],
        ),
        (
            "commit_message",
            "---\ntype: commit\nsubject: fix(api): keep the order\n---\n"
            "## Excluded Files\n- [E-1] a.txt\n- [E-2] b.txt | internal_ignore\n- [E-3] c.txt\n",
            [6, 8],
        ),
    ],
)
def test_every_malformed_entry_is_reported_with_its_line(
    artifact_type: str, text: str, lines: list[int]
) -> None:
    found = _errors(artifact_type, text)

    assert [item.line for item in found] == lines
    assert {item.rule_id for item in found} == {"SPEC010"}


@pytest.mark.parametrize(
    "text",
    [
        _FIRST_ATTEMPT.removeprefix("---\n"),
        "\n" + _FIRST_ATTEMPT,
        "```markdown\n" + _FIRST_ATTEMPT,
        "# Verdict\n" + _FIRST_ATTEMPT,
        _FIRST_ATTEMPT.replace("type: design_verdict\n---\n", "type: design_verdict\n"),
    ],
    ids=["no_opening", "blank_line_first", "code_fence_first", "title_first", "no_closing"],
)
def test_an_unreadable_frontmatter_is_named_first_and_blames_no_other_field(
    text: str, tmp_path: Path
) -> None:
    found = _diagnostics(_submit(tmp_path, text))

    assert "repair this first" in str(found[0]["message"])
    assert "'---'" in str(found[0]["message"])
    assert not {"DV010", "DV011", "DV012"} & {str(item["rule_id"]) for item in found}


def test_a_wrong_judgement_tier_does_not_hide_the_faults_of_the_body(tmp_path: Path) -> None:
    text = _FIRST_ATTEMPT.replace(
        "type: design_verdict\n", "type: design_verdict\njudgement_tier: vision\n"
    ).replace("1060,285,360,65", "top-left")

    found = [item["rule_id"] for item in _diagnostics(_submit(tmp_path, text))]

    assert found == ["DV009", "DV004", "DV011", "DV012", "DV012"]


def test_a_skipped_commit_is_not_refused_for_its_excluded_files() -> None:
    text = "---\ntype: skip\nreason: nothing to commit\n---\n## Excluded Files\n- [E-1] a.txt\n"

    assert _errors("commit_message", text) == []


def test_many_errors_arrive_in_a_short_reply_that_keeps_every_kind(tmp_path: Path) -> None:
    findings = "".join(
        f"- [B-{number}] cap-001 | top | hierarchy | info | Text.\n" for number in range(300)
    )
    result = _submit(tmp_path, _FIRST_ATTEMPT + findings)

    payload = json.loads(result.content[0].text or "{}")
    found = must_dict_list(payload["diagnostics"])
    assert len(found) == 10
    assert [item["rule_id"] for item in found] == ["DV004"] * 6 + _ALL_ACTIVE_RUN_FIELDS
    assert "and 294 more of the same kind, line 31, 32" in str(found[5]["message"])
    assert payload["counts"]["error"] == 304
    assert len(result.content[0].text or "") < 6_000


def test_a_long_handle_is_shortened(tmp_path: Path) -> None:
    text = _FIRST_ATTEMPT.replace(
        "cell_ids: cap-001,cap-002", "cell_ids: cap-001,cap-002\nbefore_handles: " + "a" * 5_000
    )

    found = _diagnostics(_submit(tmp_path, text))

    assert found[0]["rule_id"] == "SPEC010"
    assert len(str(found[0]["message"])) < 300


def test_the_retry_hint_is_as_short_as_the_reply(tmp_path: Path) -> None:
    text = (
        "---\ntype: commit_review\nverdict: approve\ntree_sha: " + "a" * 40 + "\n---\n## Actions\n"
    ) + "".join(f"- [A-{number}] delete_file\n" for number in range(300))
    session, workspace = planning_session(), MockWorkspace(tmp_path)

    handle_submit_md_artifact(
        session, workspace, {"artifact_type": "commit_review", "content": text}
    )

    hints = list(tmp_path.rglob("last_retry_error_*.txt"))
    assert len(hints) == 1
    hint = hints[0].read_text(encoding="utf-8")
    assert hint.count("SPEC010") == 10
    assert "and 290 more of the same kind" in hint
