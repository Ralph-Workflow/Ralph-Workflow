from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git.merge import branch_sha
from ralph.git.merge_obstructions import ancestry_state
from ralph.git.remote_push import UP_TO_DATE_DETAIL, push_branch_to_single_remote
from ralph.pipeline._commits_a_landing_lacks import commits_a_landing_lacks
from ralph.pipeline._integration_action import RebaseOutcomeKind
from ralph.pipeline._publication_state_machine import PublicationDecision
from ralph.pipeline.auto_integrate_catchup import observe_remote_target_sha
from ralph.pipeline.auto_integrate_ff import checkout_obstacle, tell_checkout_waits
from ralph.pipeline.auto_integrate_record import clear_record, read_record, write_record
from ralph.pipeline.auto_integrate_remote_constants import (
    FETCH_TIMEOUT_SECONDS,
    REMOTE_ALREADY_CURRENT,
    REMOTE_PUSHED,
    remote_sync_enabled,
    remote_target_name,
)
from ralph.pipeline.auto_integrate_sync import (
    REFRESH_ALREADY_CURRENT,
    REFRESH_DIVERGED,
    REFRESH_LOCAL_AHEAD,
    REFRESH_ORIGIN_AHEAD,
    refresh_target_from_remote,
    remote_configured,
)
from ralph.pipeline.auto_integrate_transition import MARK_REINTEGRATE_PENDING

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ralph.config.models import UnifiedConfig
    from ralph.pipeline.rebase_state import RebaseState

__all__ = [
    "LandedPastCheckout",
    "land_past_checkout",
    "newer_remote_target",
    "release_pushed_landing",
]

_ROUNDS: Final = 6
_FETCHED: Final = frozenset(
    {REFRESH_ALREADY_CURRENT, REFRESH_DIVERGED, REFRESH_LOCAL_AHEAD, REFRESH_ORIGIN_AHEAD}
)


@dataclass(frozen=True, slots=True)
class LandedPastCheckout:
    commit: str
    remote: str
    pushed: bool

    def recorded_in(self, record: RebaseState, target: str) -> RebaseState:
        return record.set_publication_decision(PublicationDecision.PUBLICATION_TERMINAL).model_copy(
            update={
                "fast_forwarded": True,
                "last_reason": None,
                "last_target": target,
                "last_remote": self.remote,
                "last_push": f"pushed {target} to {self.remote}" if self.pushed else None,
                "last_pushed_sha": self.commit,
                "last_remote_sync": REMOTE_PUSHED if self.pushed else REMOTE_ALREADY_CURRENT,
                "last_outcome": RebaseOutcomeKind.REMOTE_PUSHED,
            }
        )


def newer_remote_target(
    config: UnifiedConfig | None, root: Path, target: str
) -> tuple[str, str] | None:
    if config is None or not remote_sync_enabled(config):
        return None
    remote = remote_target_name(config)
    if not _is_ahead(root, target, observe_remote_target_sha(root, remote, target)):
        return None
    tip = _fetched_tip(root, target, remote)
    if tip is None or not _is_ahead(root, target, tip):
        return None
    return f"refs/remotes/{remote}/{target}", tip


def _is_ahead(root: Path, target: str, tip: str | None) -> bool:
    local = branch_sha(root, target)
    if tip is None or local is None or tip == local:
        return False
    return ancestry_state(root, local, tip) is True


def release_pushed_landing(root: Path) -> None:
    record = read_record(root)
    if record is not None and record.reintegrate_pending:
        write_record(
            root, record.with_transition(MARK_REINTEGRATE_PENDING, reintegrate_pending=False)
        )
    clear_record(root)


def _fetched_tip(root: Path, target: str, remote: str) -> str | None:
    answer = refresh_target_from_remote(
        root, target, timeout_seconds=FETCH_TIMEOUT_SECONDS, remote=remote
    )
    return observe_remote_target_sha(root, remote, target) if answer in _FETCHED else None


def land_past_checkout(
    config: UnifiedConfig | None,
    root: Path,
    target: str,
    commit: str,
    reason: str,
    integrate: Callable[[str, str], str | RebaseState],
) -> LandedPastCheckout | RebaseState | None:
    obstacle = checkout_obstacle(reason)
    if config is None or not obstacle:
        return None
    remote = remote_target_name(config)
    if not remote_sync_enabled(config) or not remote_configured(root, remote):
        tell_checkout_waits(root, target, obstacle, "This run's commits wait on their own branch")
        return None
    landed = _push_past_checkout(root, target, remote, commit, integrate)
    if isinstance(landed, LandedPastCheckout):
        pushed = f"This run's commits are pushed to {landed.remote}/{target}"
        tell_checkout_waits(root, target, obstacle, pushed, pushed=True)
    if not isinstance(landed, str):
        return landed
    logger.warning(
        "The local {} could not be updated, and this run's commits are not pushed to {} either: {}. "
        "The next landing tries again",
        target,
        remote,
        landed,
    )
    return None


def _push_past_checkout(
    root: Path,
    target: str,
    remote: str,
    commit: str,
    integrate: Callable[[str, str], str | RebaseState],
) -> LandedPastCheckout | RebaseState | str:
    waits = f"{remote}/{target} kept moving while this run's commits were being integrated"
    for _ in range(_ROUNDS):
        tip = _fetched_tip(root, target, remote)
        if tip is None:
            return f"{remote} did not say where its {target} is"
        landed = ancestry_state(root, commit, tip)
        integrated = ancestry_state(root, tip, commit)
        if landed is None or integrated is None:
            return f"git did not say whether {remote}/{target} contains this run's commits"
        if landed:
            return LandedPastCheckout(commit, remote, pushed=False)
        if not integrated:
            result = integrate(f"refs/remotes/{remote}/{target}", tip)
            if not isinstance(result, str):
                return result
            commit = result
            continue
        lacking = commits_a_landing_lacks(root, target, commit)
        if lacking:
            waits = lacking
            break
        push = push_branch_to_single_remote(root, target, remote=remote, commit=commit)
        if push.success:
            return LandedPastCheckout(commit, remote, pushed=push.detail != UP_TO_DATE_DETAIL)
        waits = push.summary
        if not push.lost_race:
            break
    return waits
