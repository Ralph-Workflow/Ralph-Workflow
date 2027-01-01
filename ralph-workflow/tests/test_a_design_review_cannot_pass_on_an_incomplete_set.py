from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.artifacts.canonical_submit import check_fallback_artifact
from ralph.mcp.artifacts.markdown import MarkdownArtifactError
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.tools.client_tool_names import TOOL_NAME_PREFIX_ENV
from ralph.mcp.tools.coordination import handle_declare_complete
from ralph.mcp.tools.md_artifact import (
    handle_edit_md_artifact,
    handle_finalize_md_artifact,
    handle_stage_md_artifact,
    handle_submit_md_artifact,
    handle_verify_md_artifact,
)
from ralph.mcp.tools.workspace import handle_media_capture_tool, handle_read_media
from ralph.pipeline.design_review_notice import design_review_analysis_notice
from tests._capture_project import project_whose_capture_writes_a_folder
from tests._capture_stand_in import capture_without_processes, copy_page
from tests.mock_session_with_manifest import MockSessionWithManifest

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from ralph.mcp.tools.tool_result import ToolResult
    from ralph.workspace import FsWorkspace

_CAPTURE = 'cat page.png > "$RALPH_CAPTURE_OUTPUT"\n'
_FAILURE = '[ "$RALPH_CAPTURE_VIEWPORT_WIDTH $RALPH_CAPTURE_STATE" = "1440 error" ] && exit 3\n'
_RESULT = """---
type: development_result
status: completed
---
## Summary

The shop is restyled.
"""
_FINDINGS = {
    "pass": "",
    "fail": "- [F-1] cap-1 | 0,0,10,10 | clipping | blocker | The button is cut off\n",
}

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_pass_on_an_incomplete_set_is_refused_with_the_missing_pictures": (
        "one failed picture no longer ends the set, so the picture after it is taken and only the "
        "failed one is missing"
    ),
}


def _fail_at_one_picture(root: Path, env: Mapping[str, str]) -> int:
    picture = (env["RALPH_CAPTURE_VIEWPORT_WIDTH"], env["RALPH_CAPTURE_STATE"])
    return 3 if picture == ("1440", "error") else copy_page(root, env)


@pytest.fixture
def workspace(
    workspace_with_real_captures: FsWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> FsWorkspace:
    scripts = {_CAPTURE: copy_page, _FAILURE + _CAPTURE: _fail_at_one_picture}
    capture_without_processes(monkeypatch, tmp_path, scripts)
    return workspace_with_real_captures


@pytest.fixture
def workspace_with_real_captures(tmp_path: Path) -> FsWorkspace:
    workspace = project_whose_capture_writes_a_folder(tmp_path)
    workspace.write("capture.sh", _CAPTURE)
    return workspace


def _capture(workspace: FsWorkspace, *, fails: bool) -> str:
    workspace.write("capture.sh", _FAILURE + _CAPTURE if fails else _CAPTURE)
    session = MockSessionWithManifest("media.capture", broker_secret="secret")
    result = handle_media_capture_tool(session, workspace, {"target": "/shop"})
    assert result.is_error is fails
    return str(json.loads(result.content[0].text)["captures"][0]["uri"])


def _session(required: str | None) -> AgentSession:
    return AgentSession(
        session_id="development-1",
        run_id="run-1",
        drain="development",
        capabilities={"artifact.submit", "artifact.plan_read"},
        required_artifact_type=required,
    )


def _verdict(status: str, before: str, after: str) -> dict[str, object]:
    return {
        "artifact_type": "design_verdict",
        "content": (
            f"---\ntype: design_verdict\nstatus: {status}\njudgement_tier: on-demand\n---\n"
            "## Capture Provenance\n\n"
            "run_id: run-1\nverdict_id: verdict-1\ntarget: /shop\nbefore_id: before-1\n"
            "after_id: after-1\ncell_ids: cap-1\n"
            f"before_handles: {before}\nafter_handles: {after}\n\n"
            "## Design Intent\n\n- [I-1] A calm shop page\n\n"
            f"## Findings\n\n{_FINDINGS[status]}\n"
            f"## Verdict\n\n- [V-1] {status} | Seen in cap-1\n"
        ),
    }


def _text(result: ToolResult) -> str:
    return "".join(getattr(block, "text", "") for block in result.content)


def _declare(session: AgentSession, workspace: FsWorkspace) -> ToolResult:
    return handle_declare_complete(session, workspace, {"summary": "done"}, now_fn=lambda: 1)


@pytest.mark.parametrize("place", ["before_handles", "after_handles"])
def test_a_pass_on_an_incomplete_set_is_refused_with_the_missing_pictures(
    workspace: FsWorkspace, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    monkeypatch.setenv(TOOL_NAME_PREFIX_ENV, "mcp__ralph__")
    whole = _capture(workspace, fails=False)
    partial = _capture(workspace, fails=True)
    handles = (partial, whole) if place == "before_handles" else (whole, partial)
    handle_read_media(MockSessionWithManifest("media.read"), workspace, {"path": partial})
    verdict = _verdict("pass", *handles)

    checked = handle_verify_md_artifact(_session(None), workspace, verdict)
    refused = handle_submit_md_artifact(_session(None), workspace, verdict)

    assert checked.is_error and refused.is_error
    text = _text(refused)
    assert "DV013" in text
    assert f"{partial} in {place}" in text
    assert "1440x900 light error." in text
    assert "Call mcp__ralph__media_capture with the same target once more" in text
    assert "submit no design_verdict" in text


def test_the_refusal_asks_for_one_repeat_and_not_for_more(workspace: FsWorkspace) -> None:
    _capture(workspace, fails=True)
    partial = _capture(workspace, fails=True)

    text = _text(
        handle_submit_md_artifact(_session(None), workspace, _verdict("pass", partial, partial))
    )

    assert "once more if you have not repeated it yet" in text
    assert "or if its last `next_step` asks for it" in text
    assert "If it failed again, submit no design_verdict" in text


def test_a_fault_seen_in_an_incomplete_set_can_be_reported(workspace: FsWorkspace) -> None:
    partial = _capture(workspace, fails=True)

    result = handle_submit_md_artifact(
        _session(None), workspace, _verdict("fail", partial, partial)
    )

    assert not result.is_error, _text(result)


def test_a_pass_on_a_complete_set_is_accepted_after_an_incomplete_one(
    workspace_with_real_captures: FsWorkspace,
) -> None:
    workspace = workspace_with_real_captures
    _capture(workspace, fails=True)
    whole = _capture(workspace, fails=False)

    result = handle_submit_md_artifact(_session(None), workspace, _verdict("pass", whole, whole))

    assert not result.is_error, _text(result)


def test_a_set_that_is_no_longer_recorded_is_not_held_against_a_pass(
    workspace: FsWorkspace,
) -> None:
    partial = _capture(workspace, fails=True)
    workspace.remove(".agent/tmp/media_registry.json")

    result = handle_submit_md_artifact(
        _session(None), workspace, _verdict("pass", partial, partial)
    )

    assert not result.is_error, _text(result)


def test_a_refused_verdict_does_not_undo_an_accepted_result(workspace: FsWorkspace) -> None:
    session = _session("development_result")
    accepted = handle_submit_md_artifact(
        session, workspace, {"artifact_type": "development_result", "content": _RESULT}
    )
    assert not accepted.is_error, _text(accepted)
    partial = _capture(workspace, fails=True)
    assert handle_submit_md_artifact(
        session, workspace, _verdict("pass", partial, partial)
    ).is_error

    declared = _declare(session, workspace)

    assert not declared.is_error, _text(declared)
    assert _text(declared).startswith("Task declared complete:")


def test_a_refused_required_result_still_stops_the_completion(workspace: FsWorkspace) -> None:
    session = _session("development_result")
    broken = {"artifact_type": "development_result", "content": _RESULT.replace("completed", "x")}
    assert handle_submit_md_artifact(session, workspace, broken).is_error

    assert "VALIDATION FAILURE" in _text(_declare(session, workspace))


def _hand_in(
    way: str, session: AgentSession, workspace: FsWorkspace, document: dict[str, object]
) -> ToolResult:
    if way == "submit":
        return handle_submit_md_artifact(session, workspace, document)
    kind = {"artifact_type": document["artifact_type"]}
    handle_stage_md_artifact(session, workspace, {**document, "mode": "replace_all"})
    if way == "finalize":
        return handle_finalize_md_artifact(session, workspace, kind)
    edits = [{"oldText": "A calm shop page", "newText": "A quiet shop page"}]
    return handle_edit_md_artifact(session, workspace, {**kind, "edits": edits})


@pytest.mark.parametrize("way", ["submit", "finalize", "edit"])
def test_an_accepted_verdict_does_not_hide_a_refused_required_result(
    workspace: FsWorkspace, way: str
) -> None:
    session = _session("development_result")
    good = {"artifact_type": "development_result", "content": _RESULT}
    broken = {"artifact_type": "development_result", "content": _RESULT.replace("completed", "x")}
    assert not handle_submit_md_artifact(session, workspace, good).is_error
    assert handle_submit_md_artifact(session, workspace, broken).is_error
    whole = _capture(workspace, fails=False)
    verdict = _hand_in(way, session, workspace, _verdict("pass", whole, whole))
    assert not verdict.is_error, _text(verdict)
    assert json.loads(_text(verdict)).get("validation_recovered") is not True

    assert "VALIDATION FAILURE" in _text(_declare(session, workspace))

    assert not handle_submit_md_artifact(session, workspace, good).is_error
    declared = _declare(session, workspace)
    assert not declared.is_error, _text(declared)


def test_a_pipeline_that_requires_the_verdict_is_stopped_by_its_refusal(
    workspace: FsWorkspace,
) -> None:
    session = _session("design_verdict")
    partial = _capture(workspace, fails=True)
    assert handle_submit_md_artifact(
        session, workspace, _verdict("pass", partial, partial)
    ).is_error

    declared = _declare(session, workspace)

    assert declared.is_error
    assert "DV013" in _text(declared)


def test_a_verdict_left_as_a_file_passes_the_same_check(workspace: FsWorkspace) -> None:
    partial = _capture(workspace, fails=True)
    verdict = _verdict("pass", partial, partial)
    workspace.write(".agent/tmp/design_verdict.md", str(verdict["content"]))

    with pytest.raises(MarkdownArtifactError) as refused:
        check_fallback_artifact(workspace.root, "design_verdict")

    assert {item.rule_id for item in refused.value.diagnostics} == {"DV013"}


def test_the_notice_about_the_refused_draft_names_the_reason(workspace: FsWorkspace) -> None:
    partial = _capture(workspace, fails=True)
    handle_submit_md_artifact(_session(None), workspace, _verdict("pass", partial, partial))

    notice = design_review_analysis_notice(workspace.root)

    assert "DV013" in notice
    assert "the draft is valid" not in notice
