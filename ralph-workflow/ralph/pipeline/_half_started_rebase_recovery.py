from __future__ import annotations

import shlex
from pathlib import Path
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git._held_back_state import worktree_git_dir
from ralph.git.git_call_policy import GIT_CALL_FAILURES
from ralph.git.live_git_process import free_left_locks, name_left_locks
from ralph.git.merge import is_ancestor
from ralph.git.rebase.finished_rebase import (
    end_finished_rebase,
    finished_rebase,
    way_out_of_finished_rebase,
)
from ralph.git.rebase.half_started_rebase import (
    half_started_rebase,
    way_out_of_half_started_rebase,
)
from ralph.git.rebase.rebase_continuation import RebaseContinuationError, continue_rebase_at
from ralph.git.rebase.unapplied_pick import (
    is_between_two_commits,
    put_back_unapplied_pick,
    unapplied_pick,
    way_out_of_unapplied_pick,
)
from ralph.git.rebase.undo_half_started_rebase import undo_half_started_rebase
from ralph.pipeline._pending_rebase_continue import (
    forget_pending_continuation,
    only_the_prepared_commit_was_made,
)
from ralph.pipeline.conflict_resolution.rebase_loop import current_rebase_identity
from ralph.pipeline.integration_actions import current_clock

if TYPE_CHECKING:
    from ralph.git.rebase.finished_rebase import FinishedRebase
    from ralph.git.rebase.half_started_rebase import HalfStartedRebase
    from ralph.pipeline.auto_integrate_record import IntegrationRecord

__all__ = ["settle_half_started_rebase", "waits_for_a_half_started_rebase"]

_A_SHORT_WAIT_SECONDS: Final = 2.0


def settle_half_started_rebase(root: Path, record: IntegrationRecord | None) -> str:
    folder = _folder_of_the_rebase(root, record)
    try:
        finished = finished_rebase(folder, started_at=record.pre_feature_sha if record else "")
        if finished is not None:
            return _settle_finished_rebase(folder, finished, record)
        half = half_started_rebase(folder)
        if half is None:
            return _settle_begun_rebase(folder, record)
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


def _settle_finished_rebase(
    folder: Path, finished: FinishedRebase, record: IntegrationRecord | None
) -> str:
    if (
        record is None
        or finished.started_at != record.pre_feature_sha
        or not _is_recorded_target(folder, finished.onto, record.pre_target_sha)
    ):
        return way_out_of_finished_rebase(finished)
    free_left_locks(folder, finished.folder.parent, sleep=current_clock().sleep)
    return end_finished_rebase(
        folder, finished, resolved_to_nothing=record.stops_resolved_to_nothing
    )


def _settle_begun_rebase(folder: Path, record: IntegrationRecord | None) -> str:
    git_dir = worktree_git_dir(folder)
    if git_dir is None or not (git_dir / "rebase-merge").is_dir():
        return ""
    started_at, onto = current_rebase_identity(folder)
    if started_at is None:
        return ""
    own = (
        record is not None
        and record.phase == "integrating"
        and started_at == record.pre_feature_sha
        and _is_recorded_target(folder, onto or "", record.pre_target_sha)
    )
    blocked = ""
    if own:
        free_left_locks(folder, git_dir, sleep=current_clock().sleep)
        blocked = _shared_lock_that_stays(folder, git_dir)
    pick = None if blocked else unapplied_pick(folder)
    if pick is None:
        if (
            blocked
            or not own
            or not (
                is_between_two_commits(folder)
                or (record and only_the_prepared_commit_was_made(folder, record))
            )
        ):
            return blocked
        locks = name_left_locks(git_dir)
        return _stopped_between(folder, locks) if locks else _go_on(folder)
    if not own or name_left_locks(git_dir):
        return way_out_of_unapplied_pick(pick)
    unsettled = put_back_unapplied_pick(folder, pick)
    if not unsettled:
        logger.warning(
            "git was stopped while it applied {} in {}; Ralph put the commit back on git's list, "
            "so that the rebase applies it again",
            pick.name,
            folder,
        )
    return unsettled or _go_on(folder)


def _shared_lock_that_stays(folder: Path, git_dir: Path) -> str:
    pointer = git_dir / "commondir"
    shared = git_dir / pointer.read_text(encoding="utf-8").strip() if pointer.exists() else git_dir
    lock = shared.resolve() / "packed-refs.lock"
    if lock.exists():
        current_clock().sleep(_A_SHORT_WAIT_SECONDS)
    if not lock.exists():
        return ""
    return (
        f"the rebase in {folder} waits for {lock}, which all worktrees share: git cannot end a "
        "commit cleanly while it is there. Ralph removes it as soon as it is proven that no "
        "process holds it, and then goes on by itself. If no git program works in this repository, "
        f"`rm {shlex.quote(str(lock))}` is faster"
    )


def _stopped_between(folder: Path, locks: str) -> str:
    return (
        f"git was stopped between two commits of the rebase in {folder}. {locks}Ralph then goes "
        "on with the rebase by itself"
    )


def _go_on(folder: Path) -> str:
    forget_pending_continuation(folder)
    try:
        continue_rebase_at(folder)
    except RebaseContinuationError as exc:
        if is_between_two_commits(folder) or unapplied_pick(folder) is not None:
            return f"git could not go on with the rebase in {folder}: {exc}"
    return ""


def waits_for_a_half_started_rebase(root: Path, record: IntegrationRecord | None) -> bool:
    try:
        folder = _folder_of_the_rebase(root, record)
        began = record.pre_feature_sha if record else ""
        return finished_rebase(folder, started_at=began) is not None or any(
            stuck(folder) is not None for stuck in (half_started_rebase, unapplied_pick)
        )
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
