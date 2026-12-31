from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.artifacts.md_draft_io import unsubmitted_draft_divergence
from ralph.mcp.tools.md_artifact import (
    handle_edit_md_artifact,
    handle_finalize_md_artifact,
    handle_stage_md_artifact,
    handle_submit_md_artifact,
)
from tests._tool_artifact_2_helper_mocksession import MockSession
from tests._tool_artifact_2_helper_mockworkspace import MockWorkspace

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_TYPE = "development_result"
_DOCUMENT = (
    f"---\ntype: {_TYPE}\nstatus: completed\n---\n\n## Summary\n\n"
    "- [SUM-1] Done, with a tab\there, two blanks  \n  and `\\r\\n` as text.\n"
)


def _submit(root: Path, content: str) -> None:
    result = handle_submit_md_artifact(
        MockSession(), MockWorkspace(root), {"artifact_type": _TYPE, "content": content}
    )
    assert not result.is_error, json.dumps(result.content[0].text)


def _stage_and_finalize(root: Path, content: str) -> None:
    session, workspace = MockSession(), MockWorkspace(root)
    handle_stage_md_artifact(session, workspace, {"artifact_type": _TYPE, "content": content})
    assert not handle_finalize_md_artifact(session, workspace, {"artifact_type": _TYPE}).is_error


def _repair_a_draft(root: Path, content: str) -> None:
    session, workspace = MockSession(), MockWorkspace(root)
    heading = content[content.index("## Summary") : content.index("- [SUM-1]")]
    typo = heading.replace("Summary", "Sumary")
    broken = content.replace(heading, typo)
    handle_stage_md_artifact(session, workspace, {"artifact_type": _TYPE, "content": broken})
    edit = {"oldText": typo, "newText": heading}
    result = handle_edit_md_artifact(session, workspace, {"artifact_type": _TYPE, "edits": [edit]})
    assert not result.is_error, json.dumps(result.content[0].text)


@pytest.mark.parametrize("line_end", ["\n", "\r\n", "\r"])
@pytest.mark.parametrize("submit", [_submit, _stage_and_finalize, _repair_a_draft])
def test_the_line_ending_of_a_document_does_not_matter(
    tmp_path: Path, submit: Callable[[Path, str], None], line_end: str
) -> None:
    submit(tmp_path, _DOCUMENT.replace("\n", line_end))

    result = tmp_path / f".agent/artifacts/{_TYPE}.md"
    assert result.read_bytes() == _DOCUMENT.encode("utf-8")
    assert unsubmitted_draft_divergence(result.parent, _TYPE, result) is None
