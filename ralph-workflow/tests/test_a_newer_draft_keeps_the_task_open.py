from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

from ralph.agents.completion_signals import completion_signals_terminal, evaluate_completion
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.tools.coordination import handle_declare_complete
from ralph.mcp.tools.md_artifact import (
    handle_discard_md_draft,
    handle_finalize_md_artifact,
    handle_stage_md_artifact,
    handle_submit_md_artifact,
)
from ralph.phases.required_artifacts import RequiredArtifact
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.mcp.tools.tool_result import ToolResult

_RUN_ID = "run-1"
_TYPE = "product_spec"
_RESULT = f".agent/artifacts/{_TYPE}.md"
_DRAFT = f".agent/artifacts/.{_TYPE}.draft.md"
_FALLBACK = f".agent/tmp/{_TYPE}.md"
_NOON = 1_767_096_000


def _document(title: str) -> str:
    return (
        f"---\ntype: {_TYPE}\n---\n## Title\n- [T1] {title}\n## Scope\n- [S1] Scope\n"
        "## Goals\n- [G1] Goal\n## Users\n- [U1] Agents\n"
        "## Success Criteria\n- [C1] Submitted before the end\n"
    )


def _session() -> AgentSession:
    return AgentSession(
        session_id="planning-1",
        run_id=_RUN_ID,
        drain="planning",
        capabilities={"artifact.submit", "artifact.plan_read", "artifact.plan_write"},
        required_artifact_type=_TYPE,
    )


def _declare(session: AgentSession, root: Path) -> ToolResult:
    return handle_declare_complete(
        session, FsWorkspace(root), {"summary": "Spec written"}, now_fn=lambda: 1
    )


def _text(result: ToolResult) -> str:
    return "".join(getattr(block, "text", "") for block in result.content)


def _is_terminal(root: Path) -> bool:
    return completion_signals_terminal(
        evaluate_completion(
            root,
            required_artifact=RequiredArtifact(
                phase="planning",
                artifact_type=_TYPE,
                artifact_path=_RESULT,
                markdown_path=None,
                normalizer=None,
            ),
            run_id=_RUN_ID,
        )
    )


def _result_with_a_later_draft(session: AgentSession, root: Path, result: str) -> None:
    if result == _RESULT:
        handle_submit_md_artifact(
            session, FsWorkspace(root), {"artifact_type": _TYPE, "content": _document("First")}
        )
    else:
        (root / result).parent.mkdir(parents=True)
        (root / result).write_text(_document("First"), encoding="utf-8")
    handle_stage_md_artifact(
        session,
        FsWorkspace(root),
        {"artifact_type": _TYPE, "content": _document("Later"), "mode": "replace_all"},
    )
    os.utime(root / result, (_NOON, _NOON))
    os.utime(root / _DRAFT, (_NOON + 5, _NOON + 5))


@pytest.mark.parametrize("result", [_RESULT, _FALLBACK])
def test_a_draft_that_was_never_submitted_is_named_instead_of_declared_complete(
    tmp_path: Path, result: str
) -> None:
    session = _session()
    _result_with_a_later_draft(session, tmp_path, result)

    declared = _declare(session, tmp_path)

    assert declared.is_error is True
    assert "Task declared complete" not in _text(declared)
    assert f"`{_DRAFT}` (written 2025-12-30 12:00:05 UTC)" in _text(declared)
    assert f"`{result}` (written 2025-12-30 12:00:00 UTC)" in _text(declared)
    assert _is_terminal(tmp_path) is False


@pytest.mark.parametrize("result", [_RESULT, _FALLBACK])
@pytest.mark.parametrize(
    ("settle", "title"),
    [(handle_finalize_md_artifact, "Later"), (handle_discard_md_draft, "First")],
)
def test_either_next_step_of_the_refusal_completes_the_task(
    tmp_path: Path, result: str, settle: object, title: str
) -> None:
    session = _session()
    _result_with_a_later_draft(session, tmp_path, result)
    _declare(session, tmp_path)

    assert callable(settle)
    settle(session, FsWorkspace(tmp_path), {"artifact_type": _TYPE})
    declared = _declare(session, tmp_path)

    assert declared.is_error is False
    assert "Task declared complete" in _text(declared)
    assert _is_terminal(tmp_path) is True
    assert title in (tmp_path / _RESULT).read_text(encoding="utf-8")


def test_a_fallback_file_written_again_replaces_the_draft(tmp_path: Path) -> None:
    session = _session()
    _result_with_a_later_draft(session, tmp_path, _FALLBACK)
    _declare(session, tmp_path)
    os.utime(tmp_path / _FALLBACK, (_NOON + 9, _NOON + 9))

    assert _declare(session, tmp_path).is_error is False
    assert _is_terminal(tmp_path) is True


def test_a_newer_draft_with_the_same_content_completes_the_task(tmp_path: Path) -> None:
    session = _session()
    _result_with_a_later_draft(session, tmp_path, _FALLBACK)
    (tmp_path / _DRAFT).write_text(_document("First"), encoding="utf-8")
    os.utime(tmp_path / _DRAFT, (_NOON + 5, _NOON + 5))

    assert _declare(session, tmp_path).is_error is False
    assert _is_terminal(tmp_path) is True


def test_refusals_for_a_draft_count_towards_the_same_limit(tmp_path: Path) -> None:
    session = _session()
    refused = [_declare(session, tmp_path) for _ in range(2)]
    _result_with_a_later_draft(session, tmp_path, _FALLBACK)
    refused.append(_declare(session, tmp_path))
    last = _declare(session, tmp_path)

    assert all(result.is_error for result in refused)
    assert last.is_error is False
    assert "Task declared complete" not in _text(last)
    assert _DRAFT in _text(last)
