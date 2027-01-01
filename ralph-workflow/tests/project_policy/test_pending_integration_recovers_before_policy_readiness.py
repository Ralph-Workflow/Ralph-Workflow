from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from git import GitError

from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.pipeline.conflict_resolution import RebaseStop
from ralph.pipeline.state import PipelineState
from ralph.project_policy import integration_recovery
from ralph.project_policy.cli_integration import LoadResult, run_project_policy_readiness
from ralph.workspace.memory import MemoryWorkspace
from ralph.workspace.scope import WorkspaceScope

if TYPE_CHECKING:
    from collections.abc import Callable

_ROOT = "/test/pending-integration-before-readiness"


def _load_result() -> LoadResult:
    return LoadResult(
        config=UnifiedConfig(),
        workspace_scope=WorkspaceScope(root=_ROOT, allowed_roots=[_ROOT]),
        initial_state=PipelineState(phase="planning", policy_entry_phase="planning"),
        policy_bundle=None,
        run_id="pending-integration-before-readiness",
    )


def test_a_retained_integration_is_recovered_before_policy_readiness_dispatches() -> None:
    events: list[str] = []
    recovered_roots: list[Path] = []

    def recover(scope: WorkspaceScope, _config: UnifiedConfig) -> None:
        recovered_roots.append(Path(scope.root))
        events.append("integration recovered")

    def workspace() -> MemoryWorkspace:
        events.append("readiness reads the workspace")
        return MemoryWorkspace()

    run_project_policy_readiness(
        load_result=_load_result(),
        display_context=make_display_context(),
        workspace_factory=workspace,
        emit_factory=lambda _m: None,
        is_tty=lambda: False,
        catchup_factory=lambda _c, _r: None,
        recover_integration=recover,
    )

    assert events[0] == "integration recovered"
    assert "readiness reads the workspace" in events
    assert recovered_roots == [Path(_ROOT)]


@pytest.mark.parametrize("stopped_by", ["nothing", "a conflict", "a rebase stop"])
def test_the_start_tells_when_an_agent_begins_to_resolve_an_interrupted_integration(
    monkeypatch: pytest.MonkeyPatch, stopped_by: str
) -> None:
    events: list[str] = []
    stop = RebaseStop("c0ffee", "a change", ("a.txt",), stop_index=1, stop_cap=3)

    def resolve(_root: Path, _target: str, _stop: RebaseStop | None = None) -> bool:
        events.append("the agent works")
        return True

    def recover(
        scope: WorkspaceScope,
        _config: UnifiedConfig,
        *,
        conflict_resolver: Callable[[Path, str], object],
        rebase_stop_resolver: Callable[[Path, str, RebaseStop], object],
        recovery_controller: object,
    ) -> None:
        assert recovery_controller is None
        root = Path(scope.root)
        if stopped_by == "a conflict":
            conflict_resolver(root, "main")
        if stopped_by == "a rebase stop":
            rebase_stop_resolver(root, "main", stop)

    monkeypatch.setattr(
        integration_recovery, "build_recovery_context", lambda *_args: (resolve, resolve, None)
    )
    monkeypatch.setattr(integration_recovery, "run_auto_integrate_recovery_preamble", recover)

    def no_workspace() -> MemoryWorkspace:
        raise OSError("the readiness check ends here")

    run_project_policy_readiness(
        load_result=_load_result(),
        display_context=make_display_context(),
        workspace_factory=no_workspace,
        emit_factory=lambda _m: None,
        is_tty=lambda: False,
        catchup_factory=lambda _c, _r: None,
        land_readiness_commits=lambda *_args: None,
        on_agents_start=lambda: events.append("told"),
    )

    assert events == ([] if stopped_by == "nothing" else ["told", "the agent works"])


@pytest.mark.parametrize("error", [GitError("no repository"), OSError("no disk"), TypeError("no")])
def test_a_recovery_that_breaks_does_not_stop_the_start(error: Exception) -> None:
    def recover(_scope: WorkspaceScope, _config: UnifiedConfig) -> None:
        raise error

    readiness_ran: list[str] = []

    def workspace() -> MemoryWorkspace:
        readiness_ran.append("yes")
        raise OSError("the readiness check ends here")

    run_project_policy_readiness(
        load_result=_load_result(),
        display_context=make_display_context(),
        workspace_factory=workspace,
        emit_factory=lambda _m: None,
        is_tty=lambda: False,
        catchup_factory=lambda _c, _r: None,
        recover_integration=recover,
        land_readiness_commits=lambda *_args: None,
    )

    assert readiness_ran == ["yes"]
