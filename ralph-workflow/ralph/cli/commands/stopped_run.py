from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from loguru import logger

from ralph.phases.agent_commit_fold import (
    fold_agent_commits_before_integration,
    resume_agent_work,
)
from ralph.pipeline import checkpoint
from ralph.pipeline.auto_integrate_catchup import resolve_integration_target
from ralph.pipeline.integration_observation import InProgressKind, read_in_progress_kind
from ralph.policy.validation import CheckpointPolicyMismatchError
from ralph.project_policy.landing_lock import only_recovery, unfinished_landings
from ralph.project_policy.landing_recovery import landing_in_the_way, put_back_after_a_stop

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.config.models import UnifiedConfig
    from ralph.workspace.scope import WorkspaceScope

__all__ = ["SettledStart", "settle_a_stopped_run"]


class SettledStart(NamedTuple):
    blocker: str = ""
    files_changed: bool = False
    integration_is_open: bool = False
    notices: tuple[str, ...] = ()


def _integration_is_open(root: Path) -> bool:
    kind = read_in_progress_kind(root)
    return kind.is_known_good and kind.value is not InProgressKind.NONE


def _finish_integration(scope: WorkspaceScope, config: UnifiedConfig, *, resume: bool) -> None:
    from ralph.pipeline.run_loop import run_auto_integrate_recovery_preamble

    if resume:
        try:
            resumes = checkpoint.load_for_resume(scope.root) is not None
        except CheckpointPolicyMismatchError:
            resumes = False
        if resumes:
            target = resolve_integration_target(config, scope.root)
            resume_agent_work(scope.root, target)
            fold_agent_commits_before_integration(scope.root, target)
    run_auto_integrate_recovery_preamble(scope, config)


def _settle(scope: WorkspaceScope, config: UnifiedConfig | None, *, resume: bool) -> SettledStart:
    root = scope.root
    blocker = landing_in_the_way(root)
    if blocker:
        return SettledStart(blocker=blocker)
    finished = config is not None and _integration_is_open(root)
    if config is not None and finished:
        _finish_integration(scope, config, resume=resume)
    if _integration_is_open(root):
        if unfinished_landings(root):
            logger.warning(
                "an interrupted merge or rebase is still open in {}, so the uncommitted work of "
                "the stopped run stays in the stash for now; the next start tries again",
                root,
            )
        return SettledStart(files_changed=finished, integration_is_open=True)
    waiting = bool(unfinished_landings(root))
    blocker, notices = put_back_after_a_stop(root)
    return SettledStart(blocker, files_changed=finished or waiting, notices=tuple(notices))


def settle_a_stopped_run(
    scope: WorkspaceScope, config: UnifiedConfig | None, *, resume: bool
) -> SettledStart:
    with only_recovery(scope.root) as blocker:
        if blocker:
            return SettledStart(blocker=blocker)
        return _settle(scope, config, resume=resume)
