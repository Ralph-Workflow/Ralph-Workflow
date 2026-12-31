from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.agents.completion_signals import completion_signals_terminal, evaluate_completion
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.tools.coordination import handle_declare_complete
from ralph.mcp.tools.md_artifact import handle_submit_md_artifact
from ralph.phases.required_artifacts import RequiredArtifact
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.mcp.tools.tool_result import ToolResult

_RUN_ID = "run-1"
_VALID = """---
type: product_spec
---
## Title
- [T1] Title
## Scope
- [S1] Scope
## Goals
- [G1] Goal
## Users
- [U1] Agents
## Success Criteria
- [C1] Submitted before the end
"""
_FALLBACK = ".agent/tmp/product_spec.md"
_INVALID = (b"garbage", b"---\ntype: product_spec\n---\n## Title\n- [T1] Title\n", b"\xff\xfe")


def _session() -> AgentSession:
    return AgentSession(
        session_id="planning-1",
        run_id=_RUN_ID,
        drain="planning",
        capabilities={"artifact.submit", "artifact.plan_read", "artifact.plan_write"},
        required_artifact_type="product_spec",
    )


def _declare(session: AgentSession, root: Path) -> ToolResult:
    return handle_declare_complete(
        session, FsWorkspace(root), {"summary": "Spec written"}, now_fn=lambda: 1
    )


def _text(result: ToolResult) -> str:
    return "".join(getattr(block, "text", "") for block in result.content)


def _write(root: Path, content: bytes) -> None:
    (root / _FALLBACK).parent.mkdir(parents=True, exist_ok=True)
    (root / _FALLBACK).write_bytes(content)


def _is_terminal(root: Path) -> bool:
    signals = evaluate_completion(
        root,
        required_artifact=RequiredArtifact(
            phase="planning",
            artifact_type="product_spec",
            artifact_path=".agent/artifacts/product_spec.md",
            markdown_path=None,
            normalizer=None,
        ),
        run_id=_RUN_ID,
    )
    return completion_signals_terminal(signals)


@pytest.mark.parametrize("content", _INVALID)
def test_an_invalid_fallback_file_is_refused_and_a_corrected_one_accepted(
    tmp_path: Path, content: bytes
) -> None:
    session = _session()
    _write(tmp_path, content)

    refused = _declare(session, tmp_path)

    assert refused.is_error is True
    assert f"`{_FALLBACK}` is not a valid 'product_spec'" in _text(refused)
    assert "`declare_complete` again" in _text(refused)
    assert _is_terminal(tmp_path) is False
    assert (tmp_path / _FALLBACK).read_bytes() == content

    _write(tmp_path, _VALID.encode())
    assert _declare(session, tmp_path).is_error is False
    assert _is_terminal(tmp_path) is True


def test_the_refusal_carries_the_message_of_the_validator(tmp_path: Path) -> None:
    _write(tmp_path, _INVALID[1])
    submitted = handle_submit_md_artifact(
        _session(),
        FsWorkspace(tmp_path / "other"),
        {"artifact_type": "product_spec", "content": _INVALID[1].decode()},
    )

    text = _text(_declare(_session(), tmp_path))

    assert "Success Criteria" in text
    assert "Success Criteria" in _text(submitted)


def test_a_submitted_artifact_counts_whatever_the_fallback_file_holds(tmp_path: Path) -> None:
    session = _session()
    _write(tmp_path, b"garbage")
    handle_submit_md_artifact(
        session,
        FsWorkspace(tmp_path),
        {"artifact_type": "product_spec", "content": _VALID},
    )

    assert _declare(session, tmp_path).is_error is False


def test_an_unreadable_fallback_path_is_named_without_the_absolute_path(tmp_path: Path) -> None:
    (tmp_path / _FALLBACK).mkdir(parents=True)

    text = _text(_declare(_session(), tmp_path))

    assert f"`{_FALLBACK}` is not a valid 'product_spec'" in text
    assert str(tmp_path) not in text


def test_the_refusal_asks_for_the_whole_document_in_one_step(tmp_path: Path) -> None:
    text = _text(_declare(_session(), tmp_path))

    assert "write the whole document in one step" in text
    assert f"`{_FALLBACK}.part`" in text
    assert "rename" in text


@pytest.mark.parametrize("submission_was_rejected", [False, True])
@pytest.mark.parametrize("fallback", [None, b"garbage"])
def test_an_agent_that_cannot_deliver_is_told_to_stop(
    tmp_path: Path, submission_was_rejected: bool, fallback: bytes | None
) -> None:
    session = _session()
    if submission_was_rejected:
        handle_submit_md_artifact(
            session,
            FsWorkspace(tmp_path),
            {"artifact_type": "product_spec", "content": "garbage"},
        )
    if fallback is not None:
        _write(tmp_path, fallback)

    replies = [_declare(session, tmp_path) for _ in range(8)]

    assert [reply.is_error for reply in replies] == [True, True, True, False] * 2
    last = _text(replies[3])
    assert last.startswith(_text(replies[2]))
    assert "`ralph_submit_md_artifact` with artifact_type 'product_spec'" in last or (
        submission_was_rejected and "VALIDATION FAILURE" in last
    )
    assert "cannot do it, stop now and end your turn" in last
    assert "Task declared complete" not in last
    assert _is_terminal(tmp_path) is False
