from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ralph.git.kept_versions import remove_old_versions
from ralph.git.no_longer_ignored import files_to_leave_out
from ralph.git.saved_local_files import name_saved_files, take_in_leftovers
from ralph.pipeline.auto_integrate_record import record_path
from ralph.pipeline.auto_integrate_recovery import build_recovery_context
from ralph.pipeline.integration_preservation_bundle import name_changes_that_are_not_back
from ralph.pipeline.open_operation import put_back_when_nothing_is_open
from ralph.pipeline.run_loop import run_auto_integrate_recovery_preamble
from ralph.pipeline.stalled_retained_hold import release_superseded_record
from ralph.project_policy.development_set_aside import warn_of_work_left_in_a_stash

if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.config.models import UnifiedConfig
    from ralph.pipeline.auto_integrate_resolve import ConflictResolver
    from ralph.pipeline.conflict_resolution import RebaseStop, RebaseStopResolver
    from ralph.pipeline.resolution_outcome import StopResolutionOutcome
    from ralph.workspace.scope import WorkspaceScope


def recover_interrupted_integration(
    scope: WorkspaceScope, config: UnifiedConfig, on_agents_start: Callable[[], None]
) -> object:
    root = Path(scope.root)
    warn_of_work_left_in_a_stash(root)
    take_in_leftovers(root)
    put_back_when_nothing_is_open(root)
    files_to_leave_out(root)
    name_saved_files(root)
    name_changes_that_are_not_back(root, root / ".agent")
    remove_old_versions(root, record_path)
    release_superseded_record(root)
    on_conflict, on_rebase_stop, controller = build_recovery_context(scope, config)
    try:
        return run_auto_integrate_recovery_preamble(
            scope,
            config,
            conflict_resolver=_told_before_conflict(on_conflict, on_agents_start),
            rebase_stop_resolver=_told_before_rebase_stop(on_rebase_stop, on_agents_start),
            recovery_controller=controller,
        )
    finally:
        put_back_when_nothing_is_open(root)


def _told_before_conflict(
    resolve: ConflictResolver | None, on_agents_start: Callable[[], None]
) -> ConflictResolver | None:
    if resolve is None:
        return None

    def told(root: Path, target: str) -> StopResolutionOutcome:
        on_agents_start()
        return resolve(root, target)

    return told


def _told_before_rebase_stop(
    resolve: RebaseStopResolver | None, on_agents_start: Callable[[], None]
) -> RebaseStopResolver | None:
    if resolve is None:
        return None

    def told(root: Path, target: str, stop: RebaseStop) -> bool | StopResolutionOutcome:
        on_agents_start()
        return resolve(root, target, stop)

    return told


__all__ = ["recover_interrupted_integration"]
