from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.agents.invoke.completion_quiesce import record_partial_child_edits
from ralph.prompts.commit import prompt_commit_message, prompt_commit_message_for_opencode
from ralph.prompts.last_cycle import record_cut_round
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from pathlib import Path

_DIFF = "diff --git a/a.py b/a.py\n+x = 1\n"
_CUT = "Ralph Workflow ended the development round behind this diff at its time limit"
_CHILDREN = "`ses_child` were still working when Ralph Workflow ended an attempt that had declared completion"
_HONEST = "Do not present unfinished work as finished"


def _prompts(root: Path) -> tuple[str, str]:
    return (
        prompt_commit_message(_DIFF, workspace_root=root),
        prompt_commit_message_for_opencode(
            _DIFF, submit_artifact_tool_name="ralph_ralph_submit_md_artifact", workspace_root=root
        ),
    )


@pytest.mark.parametrize("cut", [True, False])
@pytest.mark.parametrize("children", [True, False])
def test_the_author_of_the_message_is_told_what_may_be_unfinished(
    tmp_path: Path, *, cut: bool, children: bool
) -> None:
    if cut:
        record_cut_round(FsWorkspace(tmp_path), run="run-1")
    if children:
        record_partial_child_edits(tmp_path, agent="opencode", children=("ses_child",))

    for prompt in _prompts(tmp_path):
        assert (_CUT in prompt) is cut
        assert (_CHILDREN in prompt) is children
        assert (_HONEST in prompt) is (cut or children)
