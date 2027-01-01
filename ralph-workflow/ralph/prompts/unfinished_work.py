from __future__ import annotations

from contextlib import suppress
from typing import TYPE_CHECKING

from ralph.agents.invoke.completion_quiesce import clear_partial_child_edits, partial_child_edits
from ralph.prompts.last_cycle import round_was_cut, settle_cut_round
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


def forget_unfinished_work(workspace_root: Path) -> None:
    settle_cut_round(FsWorkspace(workspace_root))
    with suppress(OSError):
        clear_partial_child_edits(workspace_root)


__all__ = ["forget_unfinished_work", "unfinished_work_variables"]
