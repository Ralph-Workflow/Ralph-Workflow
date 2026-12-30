from __future__ import annotations

import json
from typing import TYPE_CHECKING

from ralph.mcp.artifacts.md_draft_io import md_draft_path
from ralph.mcp.tools.md_artifact import (
    handle_edit_md_artifact,
    handle_get_md_draft,
    handle_stage_md_artifact,
)
from ralph.workspace import FsWorkspace
from tests._support.typed_accessors import must_mapping

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.mcp.tools.coordination import ToolResult

_LONGEST_REPLY_THAT_ARRIVES_WHOLE = 4_000
_PLAN = "---\ntype: plan\n---\n\n# Plan\n\n" + "\n".join(
    f"## Unit {number}\n\nChange the runner so that step {number} \u2192 holds. "
    + "Keep it small. " * 12
    for number in range(12)
)


class _Session:
    session_id = "draft"
    run_id = ""
    explore_index: object | None = None

    @property
    def broker_secret(self) -> str | None:
        return None

    def check_capability(self, capability: str) -> object:
        return capability in {"artifact.submit", "artifact.plan_read", "artifact.plan_write"}


def _reply(result: ToolResult) -> dict[str, object]:
    return must_mapping(json.loads(result.content[0].text))


def _stage(workspace: FsWorkspace) -> dict[str, object]:
    params: dict[str, object] = {"artifact_type": "plan", "content": _PLAN, "mode": "replace_all"}
    return _reply(handle_stage_md_artifact(_Session(), workspace, params))


def _edit_every_unit(workspace: FsWorkspace, *, dry_run: bool) -> ToolResult:
    edits = [
        {"oldText": f"so that step {number} ", "newText": f"so that every step {number} "}
        for number in range(12)
    ]
    return handle_edit_md_artifact(
        _Session(), workspace, {"artifact_type": "plan", "edits": edits, "dry_run": dry_run}
    )


def test_the_reply_to_a_large_edit_arrives_whole(tmp_path: Path) -> None:
    workspace = FsWorkspace(tmp_path)
    _stage(workspace)

    result = _edit_every_unit(workspace, dry_run=False)

    assert len(result.content[0].text.encode()) < _LONGEST_REPLY_THAT_ARRIVES_WHOLE
    reply = _reply(result)
    assert reply["submitted"] is True
    assert reply["edits_applied"] == 12
    assert "every edit was written" in str(reply["diff"])


def test_a_large_preview_never_says_that_it_was_written(tmp_path: Path) -> None:
    workspace = FsWorkspace(tmp_path)
    _stage(workspace)

    result = _edit_every_unit(workspace, dry_run=True)

    assert len(result.content[0].text.encode()) < _LONGEST_REPLY_THAT_ARRIVES_WHOLE
    diff = str(_reply(result)["diff"])
    assert "diff shortened" in diff
    assert "every edit was written" not in diff
    assert "nothing was written" in diff


def test_every_draft_reply_says_where_the_draft_can_be_read_in_parts(tmp_path: Path) -> None:
    workspace = FsWorkspace(tmp_path)
    staged = _stage(workspace)
    edited = _reply(_edit_every_unit(workspace, dry_run=False))
    fetched = _reply(handle_get_md_draft(_Session(), workspace, {"artifact_type": "plan"}))

    expected = str(md_draft_path(tmp_path / ".agent" / "artifacts", "plan"))
    assert staged["draft_path"] == edited["draft_path"] == fetched["draft_path"] == expected
    assert workspace.read(expected) == fetched["content"]
    assert "`draft_path`" in str(staged["repair_hint"])
