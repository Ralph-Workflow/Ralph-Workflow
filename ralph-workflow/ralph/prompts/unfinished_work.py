from __future__ import annotations

from typing import TYPE_CHECKING

from ralph.agents.invoke.completion_quiesce import partial_child_edits
from ralph.prompts.last_cycle import round_was_cut
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from pathlib import Path


def unfinished_work_variables(workspace_root: Path | None) -> dict[str, str]:
    if workspace_root is None:
        return {"PARTIAL_CHILD_EDITS": "", "ROUND_WAS_CUT": ""}
    return {
        "PARTIAL_CHILD_EDITS": ", ".join(
            f"`{child}`" for child in partial_child_edits(workspace_root)
        ),
        "ROUND_WAS_CUT": "true" if round_was_cut(FsWorkspace(workspace_root)) else "",
    }


__all__ = ["unfinished_work_variables"]
