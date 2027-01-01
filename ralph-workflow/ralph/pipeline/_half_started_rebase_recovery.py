from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from ralph.git.git_call_policy import GIT_CALL_FAILURES
from ralph.git.live_git_process import free_left_locks
from ralph.git.merge import is_ancestor
from ralph.git.rebase.half_started_rebase import (
    half_started_rebase,
    way_out_of_half_started_rebase,
)
from ralph.git.rebase.undo_half_started_rebase import undo_half_started_rebase
from ralph.pipeline.integration_actions import current_clock

if TYPE_CHECKING:
    from ralph.git.rebase.half_started_rebase import HalfStartedRebase
    from ralph.pipeline.auto_integrate_record import IntegrationRecord

__all__ = ["settle_half_started_rebase", "waits_for_a_half_started_rebase"]


def settle_half_started_rebase(root: Path, record: IntegrationRecord | None) -> str:
    folder = _folder_of_the_rebase(root, record)
    try:
        half = half_started_rebase(folder)
        if half is None:
            return ""
        changed_nothing = not (half.files_may_have_changed or half.autostash)
        if _is_ralphs_own(folder, half, record):
            free_left_locks(folder, half.folder.parent, sleep=current_clock().sleep)
        elif not changed_nothing:
            return way_out_of_half_started_rebase(half)
        unsettled = undo_half_started_rebase(folder, half)
    except GIT_CALL_FAILURES as exc:
        return f"git did not say how far the open rebase in {folder} has come: {exc}"
    if not unsettled:
        logger.warning(
            "git was stopped while it began a rebase of {} in {}; Ralph ended that rebase, and the "
            "branch is unchanged",
            half.branch,
            folder,
        )
    return unsettled


def waits_for_a_half_started_rebase(root: Path, record: IntegrationRecord | None) -> bool:
    try:
        return half_started_rebase(_folder_of_the_rebase(root, record)) is not None
    except GIT_CALL_FAILURES as exc:
        logger.debug("the open rebase of {} could not be read: {}", root, exc)
        return False


def _folder_of_the_rebase(root: Path, record: IntegrationRecord | None) -> Path:
    if record is not None and record.operation_kind == "target_reconcile":
        return Path(record.owning_worktree or root)
    return root


def _is_ralphs_own(root: Path, half: HalfStartedRebase, record: IntegrationRecord | None) -> bool:
    if record is None or record.phase != "integrating" or half.autostash:
        return False
    branch = record.target if record.operation_kind == "target_reconcile" else record.feature_branch
    return (
        half.started_at == record.pre_feature_sha
        and half.recorded_start in ("", record.pre_feature_sha)
        and branch in (None, half.branch)
        and half.recorded_branch in ("", half.branch)
        and _is_recorded_target(root, half.onto, record.pre_target_sha)
    )


def _is_recorded_target(root: Path, onto: str, recorded: str | None) -> bool:
    return bool(onto and recorded) and (onto == recorded or is_ancestor(root, recorded or "", onto))
