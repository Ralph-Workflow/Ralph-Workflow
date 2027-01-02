from __future__ import annotations

from typing import TYPE_CHECKING

from ralph.git.git_call_policy import GIT_CALL_FAILURES
from ralph.git.live_git_process import git_may_be_at_work
from ralph.git.rebase._files_not_put_back_error import FilesNotPutBackError
from ralph.git.rebase.half_started_rebase import (
    end_half_started_rebase,
    way_out_of_half_started_rebase,
)
from ralph.git.rebase.put_files_back import KilledWrite, put_files_back

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.git.rebase.half_started_rebase import HalfStartedRebase

__all__ = ["undo_half_started_rebase"]


def undo_half_started_rebase(root: Path, half: HalfStartedRebase) -> str:
    try:
        if git_may_be_at_work(root, half.folder.parent):
            raise FilesNotPutBackError("a git process is at work here")
        if half.files_may_have_changed and half.onto:
            put_files_back(
                root,
                KilledWrite(
                    folder=half.folder,
                    before=half.started_at,
                    after=half.onto,
                    parents=(half.started_at, half.onto),
                    kept_as="half-rebase",
                    happened=f"git was stopped while it began a rebase of {half.branch}",
                ),
            )
        end_half_started_rebase(root)
    except GIT_CALL_FAILURES as exc:
        if isinstance(exc, FilesNotPutBackError) and exc.kept:
            done = (
                "Ralph began to put the files back and could not finish; all versions it found "
                f"are kept in {exc.kept}."
            )
            way_out = way_out_of_half_started_rebase(half, done=done)
            return f"{way_out}. Ralph stopped because: {exc}"
        return (
            f"{way_out_of_half_started_rebase(half)}. Ralph does not do it, because this is not "
            f"safe yet: {exc}"
        )
    return ""
