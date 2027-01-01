from __future__ import annotations

import contextlib
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from loguru import logger

from ralph._typed_attrs import read_attr
from ralph.agents.clock import Clock as AgentClock
from ralph.git.git_call_policy import GIT_CALL_FAILURES
from ralph.git.merge import (
    conflict_stage_entries,
    paths_with_conflict_markers,
    unmerged_paths,
)
from ralph.git.resolution_failure_cause import ResolutionFailureCause
from ralph.mcp.artifacts.resolver_summaries import take_resolver_summaries
from ralph.pipeline._integration_status import IntegrationStatus, build_integration_status
from ralph.pipeline._retained_resolution_scope import retained_merge_paths
from ralph.pipeline.accepted_conflict_deletions import remember_accepted_deletions
from ralph.pipeline.attempt_result import AttemptResult
from ralph.pipeline.conflict_resolution._driver_events import (
    announce_declared_decisions as _announce_declared_decisions,
)
from ralph.pipeline.conflict_resolution._driver_events import (
    emit_success as _emit_success,
)
from ralph.pipeline.conflict_resolution._driver_rounds import (
    RoundAttempt,
    _evaluate_round_attempt,
    _paths_still_unresolved,
    _run_one_round,
    paths_still_unresolved,
)
from ralph.pipeline.conflict_resolution._operator_command import operator_command_for_paths
from ralph.pipeline.conflict_resolution._resolution_termination_reason import (
    ResolutionTerminationReason,
)
from ralph.pipeline.conflict_resolution.chain_candidates import (
    session_ledger,
)
from ralph.pipeline.conflict_resolution.conflict_facts import describe_conflict
from ralph.pipeline.conflict_resolution.conflict_versions import version_names
from ralph.pipeline.conflict_resolution.declared_deletions import open_declaration
from ralph.pipeline.conflict_resolution.deletion_entry import MAIN_SIDES
from ralph.pipeline.conflict_resolution.git_worktree_observer import GitWorktreeConflictObserver
from ralph.pipeline.conflict_resolution.graph import (
    PHASE_RESOLUTION,
)
from ralph.pipeline.conflict_resolution.invoker import default_invoker as _default_invoker
from ralph.pipeline.conflict_resolution.operator_cap import (
    MonotonicClock,
)
from ralph.pipeline.conflict_resolution.pipeline_entrypoints import (
    run_conflict_resolution_pipeline,
    run_rebase_conflict_resolution_pipeline,
)
from ralph.pipeline.conflict_resolution.prompt import (
    PromptMaterializer,
    materialize_round_prompt,
    render_conflict_prompt,
)
from ralph.pipeline.conflict_resolution.rebase_loop import active_rebase_resolution_session
from ralph.pipeline.conflict_resolution.resolution_action import (
    ResolutionAction,
    select_resolution_action,
)
from ralph.pipeline.conflict_resolution.resolver_cooldown_text import resolver_cooldown_summary
from ralph.pipeline.conflict_resolution.round_status import (
    close_status_bar_scope as _restore_status_bar,
)
from ralph.pipeline.conflict_resolution.round_status import (
    push_round_status as _push_round_status,
)
from ralph.pipeline.conflict_resolution.round_verdict import (
    reset_round_reporting as _reset_round_reporting,
)
from ralph.pipeline.conflict_resolution.round_verdict import (
    resolution_halt_reason as _resolution_halt_reason,
)
from ralph.pipeline.conflict_resolution.round_verdict import (
    resolution_outcome as _verdict_resolution_outcome,
)
from ralph.pipeline.conflict_resolution.session import (
    NO_SHARED_AGENT_PATH_HALT_REASON,
    RecoveryControllerUnavailableError,
    ResolutionSession,
    begin_resolution_stop,
    ensure_session_controller,
    finalize_resolution_attempt_failure,
    invoke_resolution_agent,
    resolution_chain_agents,
)
from ralph.pipeline.conflict_resolution.sight import (
    ConflictSight,
    classify_unmerged_conflicts,
    declared_decision_paths,
    out_of_reach_escalation_message,
    out_of_reach_paths,
    out_of_reach_reasons,
    stage_mechanical_conflicts,
)
from ralph.pipeline.conflict_resolution.status import (
    conflict_status_bar_session,
)
from ralph.pipeline.conflict_resolution.status import (
    emit_conflict_phase_line as _status_emit_conflict_phase_line,
)
from ralph.pipeline.events import PipelineEvent
from ralph.pipeline.integration_actions import Clock as IntegrationClock
from ralph.pipeline.integration_actions import current_clock, install_executors
from ralph.pipeline.mechanical_finish import merged_commit_paths, unstaged_resolution_edits
from ralph.pipeline.resolution_outcome import (
    NextStrategyOutcome,
    ResolvedOutcome,
    RetryLaterOutcome,
    StopResolutionOutcome,
)
from ralph.pipeline.resolved_conflicts import remember_resolved_conflict
from ralph.pipeline.state import PipelineState
from ralph.recovery.attempt_facts import AttemptFacts

_ACTIVE_SESSION: list[ResolutionSession | None] = [None]


def stop_outcome_from_attempt_result(
    session: ResolutionSession,
    attempt: AttemptResult | StopResolutionOutcome,
    *,
    agent_name: str | None = None,
) -> StopResolutionOutcome:
    if not isinstance(attempt, AttemptResult):
        return attempt
    if attempt.event == PipelineEvent.AGENT_SUCCESS:
        return ResolvedOutcome(
            terminal_reason=session.terminal_reason,
            unresolved_paths=session.unresolved_paths,
        )
    controller = session.recovery_controller
    until: float | None = None
    if controller is not None:
        agents: list[str] = []
        if agent_name is not None:
            agents.append(agent_name)
        state = session.recovery_state
        if isinstance(state, PipelineState):
            chain = state.chain_for_phase(PHASE_RESOLUTION)
            if chain is not None:
                agents.extend(name for name in chain.agents if name not in agents)
        wait_ms = controller.earliest_available_wait_ms(PHASE_RESOLUTION, agents) if agents else 0
        if wait_ms > 0:
            until = float(controller.clock.epoch()) + (wait_ms / 1000.0)
    failure_cause = (
        session.last_failure_cause
        if session.last_failure_cause is not ResolutionFailureCause.NONE
        else None
    )
    if until is not None:
        return RetryLaterOutcome(
            until=until,
            terminal_reason=session.terminal_reason,
            unresolved_paths=session.unresolved_paths,
            failure_cause=failure_cause,
        )
    return RetryLaterOutcome(
        on_change="resolver_agent_eligibility_changed",
        terminal_reason=session.terminal_reason,
        unresolved_paths=session.unresolved_paths,
        failure_cause=failure_cause,
    )


def _resolution_outcome(session: ResolutionSession, succeeded: bool) -> StopResolutionOutcome:
    outcome = _verdict_resolution_outcome(session, succeeded)
    if (
        session.terminal_reason is ResolutionTerminationReason.NO_RUNNABLE_CANDIDATE
        or (session.halt_reason and session.halt_reason.startswith("NO_RUNNABLE_CANDIDATE"))
    ) and isinstance(outcome, NextStrategyOutcome):
        return RetryLaterOutcome(
            on_change="resolver_agent_eligibility_changed",
            terminal_reason=ResolutionTerminationReason.NO_RUNNABLE_CANDIDATE,
            unresolved_paths=session.unresolved_paths,
            failure_cause=session.last_failure_cause,
        )
    return outcome


def _reset_conflict_success(session: ResolutionSession, agent: str) -> None:
    if session.recovery_controller is not None:
        from ralph.pipeline.conflict_resolution.resolver_health import record_resolver_success

        record_resolver_success(session.recovery_controller, agent)


def build_session_integration_status(
    session: ResolutionSession,
    *,
    cause: str,
    paths_with_reasons: Sequence[tuple[str, str]] = (),
    command: str = "",
    agents_can_finish: bool = True,
    agent_reasons: Sequence[str] = (),
    relation: str | None = None,
    strategy: str | None = None,
    strategy_reason: str | None = None,
    at_risk: Sequence[str] = (),
    next_eligible_agent: str | None = None,
    until_when: str | None = None,
) -> IntegrationStatus:
    initial = session.initial_conflicted_count
    unresolved = len(session.unresolved_paths)
    done: int | None = None
    remaining: int | None = None
    if initial is not None:
        done = max(initial - unresolved, 0)
        remaining = unresolved
    return build_integration_status(
        cause=cause,
        paths_with_reasons=paths_with_reasons,
        command=command,
        agents_can_finish=agents_can_finish,
        agent_reasons=agent_reasons,
        done_count=done,
        remaining_count=remaining,
        relation=relation,
        strategy=strategy,
        strategy_reason=strategy_reason,
        at_risk=at_risk,
        next_eligible_agent=next_eligible_agent,
        until_when=until_when,
    )


def emit_conflict_phase_line(
    display: object, message: str, *, channel: str = "rebase-conflict"
) -> None:
    _status_emit_conflict_phase_line(display, message, channel=channel)


if TYPE_CHECKING:
    import threading
    from pathlib import Path

    from ralph.config.conflict_resolution_config import ConflictResolutionConfig
    from ralph.config.models import UnifiedConfig
    from ralph.display.context import DisplayContext
    from ralph.display.parallel_display import ParallelDisplay
    from ralph.pipeline.conflict_resolution.declared_deletions import DeclaredDeletions
    from ralph.pipeline.conflict_resolution.rebase_loop import RebaseStop
    from ralph.pipeline.conflict_resolution.worktree_observer import WorktreeConflictObserver
    from ralph.pipeline.factory import PipelineDeps
    from ralph.policy.models import PolicyBundle
    from ralph.recovery.agent_failure_ledger import AgentFailureLedger
    from ralph.recovery.controller import RecoveryController
    from ralph.workspace.scope import WorkspaceScope


type ResolutionInvoker = Callable[[str, "Path", int], StopResolutionOutcome | bool]

_QUERY_FAILED_SENTINEL = "<unmerged-path-query-failed>"

_CHAIN_STATE_TERMINATION_REASONS: frozenset[ResolutionTerminationReason] = frozenset(
    {
        ResolutionTerminationReason.TOOL_SURFACE_DEAD,
        ResolutionTerminationReason.CANDIDATE_UNAVAILABLE,
        ResolutionTerminationReason.NO_RUNNABLE_CANDIDATE,
    }
)


class _IntegrationClockAdapter:
    def __init__(self, clock: AgentClock) -> None:
        self._clock = clock

    def now(self) -> float:
        return self._clock.monotonic()

    def monotonic(self) -> float:
        return self._clock.monotonic()

    def epoch(self) -> float:
        return self._clock.epoch()

    def now_utc(self) -> datetime:
        return self._clock.now_utc()

    def sleep(self, seconds: float) -> None:
        self._clock.sleep(seconds)

    def wait_for_event(self, event: threading.Event, seconds: float) -> bool:
        return self._clock.wait_for_event(event, seconds)


__all__ = [
    "MonotonicClock",
    "ResolutionAction",
    "ResolutionInvoker",
    "RoundAttempt",
    "_sleep_seconds",
    "can_continue_rounds",
    "classify_unmerged_conflicts",
    "declared_decision_paths",
    "emit_conflict_phase_line",
    "finalize_resolution_attempt_failure",
    "invoke_resolution_agent",
    "out_of_reach_escalation_message",
    "out_of_reach_reasons",
    "paths_still_unresolved",
    "paths_with_conflict_markers",
    "render_conflict_prompt",
    "retained_merge_paths",
    "run_conflict_resolution_outcome",
    "run_conflict_resolution_pipeline",
    "run_rebase_conflict_resolution_outcome",
    "run_rebase_conflict_resolution_pipeline",
    "select_resolution_action",
    "stage_mechanical_conflicts",
    "stop_outcome_from_attempt_result",
    "unmerged_paths",
]


def _sleep_seconds(
    seconds: float,
    *,
    sleep: Callable[[float], None] | None = None,
    session: ResolutionSession | None = None,
) -> None:
    del session
    (sleep if sleep is not None else current_clock().sleep)(seconds)


def _extract_clock_candidate(
    active_session: ResolutionSession, pipeline_deps: PipelineDeps | None
) -> object:
    if active_session.ledger is not None:
        c1: object = read_attr(active_session.ledger, "clock", None)
        if c1 is not None:
            return c1
        c2: object = read_attr(active_session.ledger, "_clock", None)
        if c2 is not None:
            return c2
    if pipeline_deps is not None:
        c3: object = read_attr(pipeline_deps, "recovery_clock", None)
        if c3 is not None:
            return c3
    store: object = active_session.unavailability_store
    if store is None and pipeline_deps is not None:
        store = read_attr(pipeline_deps, "unavailability_store", None)
    if store is not None:
        c4: object = read_attr(store, "clock", None)
        if c4 is not None:
            return c4
        c5: object = read_attr(store, "_clock", None)
        if c5 is not None:
            return c5
    return None


def run_conflict_resolution_outcome(
    *,
    root: Path,
    target: str,
    config: UnifiedConfig,
    pipeline_deps: PipelineDeps | None = None,
    workspace_scope: WorkspaceScope | None = None,
    policy_bundle: PolicyBundle,
    display: ParallelDisplay | None,
    display_context: DisplayContext | None,
    invoke: ResolutionInvoker | None = None,
    clock: MonotonicClock | None = None,
    session: ResolutionSession | None = None,
    strategy_history: tuple[str, ...] = (),
    observer: WorktreeConflictObserver | None = None,
    prompt_materializer: PromptMaterializer | None = None,
) -> StopResolutionOutcome:
    active_session = session or _new_resolution_session(config)
    status_scope = conflict_status_bar_session(display, root)
    status_scope.__enter__()
    clock_candidate: object = _extract_clock_candidate(active_session, pipeline_deps)
    token = None
    if clock_candidate is not None and hasattr(clock_candidate, "sleep"):
        exec_clock: IntegrationClock | None = (
            clock_candidate
            if isinstance(clock_candidate, IntegrationClock)
            else (
                _IntegrationClockAdapter(clock_candidate)
                if isinstance(clock_candidate, AgentClock)
                else None
            )
        )
        if exec_clock is not None:
            token = install_executors(clock=exec_clock)
    _ACTIVE_SESSION[0] = active_session
    try:
        resolved = _run_rounds(
            root=root,
            target=target,
            config=config,
            pipeline_deps=pipeline_deps,
            workspace_scope=workspace_scope,
            policy_bundle=policy_bundle,
            display=display,
            display_context=display_context,
            invoke=invoke,
            clock=clock or time.monotonic,
            stop=None,
            session=active_session,
            strategy_history=strategy_history,
            observer=observer,
            prompt_materializer=prompt_materializer,
        )
        outcome = _resolution_outcome(active_session, resolved)
        active_session.last_resolution_outcome = outcome
        return outcome
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        logger.warning("conflict_resolution: pipeline failed: {}", exc)
        emit_conflict_phase_line(display, f"conflict resolution failed: {exc}")
        active_session.terminal_reason = ResolutionTerminationReason.EXCEPTION
        active_session.last_failure_cause = ResolutionFailureCause.AGENT_FAILURE
        outcome = _resolution_outcome(active_session, succeeded=False)
        active_session.last_resolution_outcome = outcome
        return outcome
    finally:
        _ACTIVE_SESSION[0] = None
        if token is not None:
            from ralph.pipeline.integration_actions import reset_executors

            reset_executors(token)
        _restore_status_bar(status_scope)


def run_rebase_conflict_resolution_outcome(
    *,
    root: Path,
    target: str,
    stop: RebaseStop,
    config: UnifiedConfig,
    pipeline_deps: PipelineDeps,
    workspace_scope: WorkspaceScope,
    policy_bundle: PolicyBundle,
    display: ParallelDisplay | None,
    display_context: DisplayContext | None,
    invoke: ResolutionInvoker | None = None,
    clock: MonotonicClock | None = None,
    session: ResolutionSession | None = None,
    strategy_history: tuple[str, ...] = (),
    observer: WorktreeConflictObserver | None = None,
    prompt_materializer: PromptMaterializer | None = None,
) -> StopResolutionOutcome:
    active_session = (
        session or active_rebase_resolution_session() or _new_resolution_session(config)
    )
    clock_candidate: object = _extract_clock_candidate(active_session, pipeline_deps)
    token = None
    if isinstance(clock_candidate, IntegrationClock):
        token = install_executors(clock=clock_candidate)
    _ACTIVE_SESSION[0] = active_session
    try:
        resolved = _run_rounds(
            root=root,
            target=target,
            config=config,
            pipeline_deps=pipeline_deps,
            workspace_scope=workspace_scope,
            policy_bundle=policy_bundle,
            display=display,
            display_context=display_context,
            invoke=invoke,
            clock=clock or time.monotonic,
            stop=stop,
            session=active_session,
            strategy_history=strategy_history,
            observer=observer,
            prompt_materializer=prompt_materializer,
        )
        outcome = _resolution_outcome(active_session, resolved)
        active_session.last_resolution_outcome = outcome
        return outcome
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        logger.warning("conflict_resolution: rebase stop {} failed: {}", stop.stop_index, exc)
        emit_conflict_phase_line(display, f"rebase conflict resolution failed: {exc}")
        active_session.terminal_reason = ResolutionTerminationReason.EXCEPTION
        active_session.last_failure_cause = ResolutionFailureCause.AGENT_FAILURE
        outcome = _resolution_outcome(active_session, succeeded=False)
        active_session.last_resolution_outcome = outcome
        return outcome
    finally:
        _ACTIVE_SESSION[0] = None
        if token is not None:
            from ralph.pipeline.integration_actions import reset_executors

            reset_executors(token)


def _new_resolution_session(config: UnifiedConfig) -> ResolutionSession:
    limits = config.conflict_resolution
    return ResolutionSession(
        max_rounds_per_stop=limits.max_rounds_per_stop,
        max_rebase_conflict_stops=limits.max_rebase_conflict_stops,
        max_fallback_agents=limits.max_fallback_agents,
        gitlink_policy=limits.gitlink_policy,
    )


def conflict_chain_max_retries(policy_bundle: PolicyBundle | None) -> int:
    if policy_bundle is None:
        return 0
    drain = policy_bundle.agents.agent_drains.get(PHASE_RESOLUTION)
    if drain is None:
        return 0
    chain = policy_bundle.agents.agent_chains.get(drain.chain)
    return chain.max_retries if chain is not None else 0


def _ensure_controller_best_effort(
    session: ResolutionSession,
    policy_bundle: PolicyBundle,
    pipeline_deps: PipelineDeps | None,
    config: UnifiedConfig,
    display: ParallelDisplay | None,
) -> None:
    del display
    try:
        ensure_session_controller(
            session, policy_bundle, pipeline_deps=pipeline_deps, config=config
        )
    except RecoveryControllerUnavailableError:
        return


def _bind_session_workspace(
    session: ResolutionSession,
    effective_scope: WorkspaceScope,
) -> None:
    if session.workspace is not None:
        return
    try:
        ws_obj: object = object.__getattribute__(effective_scope, "workspace")
    except AttributeError:
        ws_obj = None
    from ralph.workspace.protocol import Workspace

    if isinstance(ws_obj, Workspace):
        session.workspace = ws_obj
        return
    try:
        ws_root: object = object.__getattribute__(effective_scope, "root")
    except AttributeError:
        ws_root = None
    from pathlib import Path

    if isinstance(ws_root, Path):
        from ralph.workspace.fs import FsWorkspace

        try:
            allowed_obj: object = object.__getattribute__(effective_scope, "allowed_roots")
        except AttributeError:
            allowed_obj = ()
        allowed = allowed_obj if isinstance(allowed_obj, tuple) else ()
        session.workspace = FsWorkspace(
            ws_root,
            allowed_roots=allowed,
        )


def _bind_session_workspace_probe(session: ResolutionSession) -> None:
    if session.workspace_probe is not None:
        return
    rc = session.recovery_controller
    if rc is not None and rc.workspace_probe is not None:
        session.workspace_probe = rc.workspace_probe
        return
    from ralph.workspace.probe import DefaultWorkspaceChangeProbe

    session.workspace_probe = DefaultWorkspaceChangeProbe()


def _prepare_conflicted_paths(
    root: Path,
    stop: RebaseStop | None,
    session: ResolutionSession,
    display: ParallelDisplay | None,
    observer: WorktreeConflictObserver,
) -> tuple[tuple[str, ...], bool | None, tuple[str, ...], IntegrationStatus | None]:
    conflicted = (
        stop.conflicted_files
        if stop is not None
        else observer.retained_merge_paths(root, tuple(observer.unmerged_paths(root)))
        or unstaged_resolution_edits(root, merged_commit_paths(root))
    )
    if _QUERY_FAILED_SENTINEL in conflicted:
        session.terminal_reason = ResolutionTerminationReason.OUT_OF_REACH
        session.last_failure_cause = ResolutionFailureCause.CONTEXT_FAILURE
        session.unresolved_paths = tuple(conflicted)
        session.initial_conflicted_count = len(conflicted)
        session.halt_reason = "OUT_OF_REACH: the conflicted paths could not be read"
        emit_conflict_phase_line(
            display, "conflicted paths unreadable; nothing a resolver can repair"
        )
        return (), False, (), None
    if not conflicted:
        emit_conflict_phase_line(display, "no conflicted paths; nothing for a resolver to repair")
        return (), False, (), None
    session.out_of_reach_paths = ()
    kinds = observer.classify_unmerged_conflicts(root, conflicted)
    policy_gitlinks = [path for path, kind in kinds.items() if kind is ConflictSight.GITLINK_POLICY]
    if policy_gitlinks:
        from ralph.pipeline.conflict_resolution.deterministic_resolution import (
            _pick_and_stage_gitlinks,
        )

        staged_links = set(_pick_and_stage_gitlinks(root, policy_gitlinks, session.gitlink_policy))
        for link in staged_links:
            kinds.pop(link, None)
        conflicted = tuple(path for path in conflicted if path not in staged_links)
        if staged_links:
            emit_conflict_phase_line(
                display, "gitlink conflicts staged per policy without spending the resolution chain"
            )
        if not conflicted:
            return (), True, (), None

    unreachable = out_of_reach_paths(kinds)
    reasons: dict[str, str] = (
        observer.out_of_reach_reasons(kinds)
        if hasattr(observer, "out_of_reach_reasons")
        else out_of_reach_reasons(kinds)
    )
    reachable = tuple(path for path in conflicted if path not in set(unreachable))
    if unreachable and not reachable:
        session.terminal_reason = ResolutionTerminationReason.OUT_OF_REACH
        session.last_failure_cause = ResolutionFailureCause.AGENT_FAILURE
        session.unresolved_paths = unreachable
        session.initial_conflicted_count = len(unreachable)
        msg = (
            session.operator_action_message
            if session.operator_action_message
            and "resume point:" in session.operator_action_message
            else (
                session.halt_reason
                if session.halt_reason and "resume point:" in session.halt_reason
                else out_of_reach_escalation_message(unreachable, reasons)
            )
        )
        session.halt_reason = msg
        session.operator_action_message = msg
        emit_conflict_phase_line(
            display,
            "OUT_OF_REACH: escalating on sight without spending the chain; " + msg,
        )
        return (), False, (), None
    integration_status: IntegrationStatus | None = None
    if unreachable:
        session.out_of_reach_paths = unreachable
        msg = out_of_reach_escalation_message(unreachable, reasons)
        session.operator_action_message = msg
        session.halt_reason = msg
        integration_status = build_integration_status(
            cause=ResolutionTerminationReason.OUT_OF_REACH.value,
            paths_with_reasons=tuple(
                (path, reasons.get(path, "gitlink conflict")) for path in unreachable
            ),
            command=operator_command_for_paths(unreachable),
            agents_can_finish=False,
            done_count=0,
            remaining_count=len(unreachable),
        )
        emit_conflict_phase_line(
            display,
            "OUT_OF_REACH: no resolver can repair "
            + ", ".join(unreachable)
            + "; resolving the rest first",
        )
        conflicted = reachable
    decisions = tuple(
        path for path in observer.declared_decision_paths(kinds) if path in set(conflicted)
    )
    staged = observer.stage_mechanical_conflicts(root, kinds)
    remaining = tuple(path for path in conflicted if path not in set(staged))
    if remaining:
        return remaining, None, decisions, integration_status
    if session.out_of_reach_paths:
        _escalate_unreachable_remainder(session, display)
        outcome = False
    else:
        emit_conflict_phase_line(
            display, "mechanical conflicts staged without spending the resolution chain"
        )
        outcome = True
    return (), outcome, (), integration_status


def _declared_decision_status(root: Path, paths: tuple[str, ...]) -> IntegrationStatus | None:
    if not paths:
        return None
    try:
        entries = conflict_stage_entries(root, paths)
    except (OSError, RuntimeError, ValueError, KeyError):
        facts = tuple((path, "marker-less declaration") for path in paths)
    else:
        facts = tuple(
            (
                path,
                _declared_decision_reason(root, path, entries[path])
                if path in entries
                else "marker-less declaration",
            )
            for path in paths
        )
    session = _ACTIVE_SESSION[0] or ResolutionSession()
    initial = session.initial_conflicted_count
    return build_integration_status(
        cause="DECLARED_DECISION",
        paths_with_reasons=facts,
        command="",
        agents_can_finish=True,
        done_count=None if initial is None else 0,
        remaining_count=len(paths),
    )


def _declared_decision_reason(
    root: Path,
    path: str,
    stages: dict[int, tuple[str, str]],
) -> str:
    base = stages.get(1)
    ours = stages.get(2)
    theirs = stages.get(3)
    if ours is None or theirs is None:
        return "delete/modify declaration"
    ours_mode, ours_blob = ours
    theirs_mode, theirs_blob = theirs
    if ours_mode != theirs_mode:
        return "mode change declaration"
    try:
        binary = b"\0" in (root / path).read_bytes()
    except OSError:
        binary = False
    if binary:
        return "binary declaration"
    if base is None:
        return "rename declaration"
    if ours_blob != theirs_blob:
        return "marker-less declaration"
    return "marker-less declaration"


def _status_scope(status: IntegrationStatus) -> str:
    return status.scope


def _bootstrap_resolution_session(
    session: ResolutionSession,
    *,
    policy_bundle: PolicyBundle,
    pipeline_deps: PipelineDeps | None,
    config: UnifiedConfig,
    effective_scope: WorkspaceScope,
    invoke: ResolutionInvoker | None,
    display: ParallelDisplay | None,
) -> bool:
    if pipeline_deps is not None and session.unavailability_store is None:
        try:
            store: object = object.__getattribute__(pipeline_deps, "unavailability_store")
        except AttributeError:
            store = None
        from ralph.recovery.agent_unavailability_tracker import UnavailabilityStore

        if isinstance(store, UnavailabilityStore):
            session.unavailability_store = store
    _ensure_controller_best_effort(session, policy_bundle, pipeline_deps, config, display)
    if session.recovery_controller is None:
        session.terminal_reason = ResolutionTerminationReason.EXCEPTION
        session.last_failure_cause = ResolutionFailureCause.CONTEXT_FAILURE
        session.halt_reason = NO_SHARED_AGENT_PATH_HALT_REASON
        emit_conflict_phase_line(
            display, f"conflict resolution blocked: {NO_SHARED_AGENT_PATH_HALT_REASON}"
        )
        return True
    _bind_session_workspace(session, effective_scope)
    _bind_session_workspace_probe(session)
    return False


def _wire_session_resources(
    *,
    config: UnifiedConfig,
    session: ResolutionSession,
    strategy_history: tuple[str, ...],
    pipeline_deps: PipelineDeps | None,
    invoke: ResolutionInvoker | None,
    policy_bundle: PolicyBundle,
    display: ParallelDisplay | None,
    effective_scope: WorkspaceScope,
) -> tuple[ConflictResolutionConfig, int] | None:
    limits = config.conflict_resolution
    round_cap = (
        min(session.max_rounds_per_stop, limits.max_rounds_per_stop)
        if session.max_rounds_per_stop is not None
        else limits.max_rounds_per_stop
    )
    is_rotation = bool(strategy_history)
    begin_resolution_stop(session, is_strategy_rotation=is_rotation)
    if _bootstrap_resolution_session(
        session,
        policy_bundle=policy_bundle,
        pipeline_deps=pipeline_deps,
        config=config,
        effective_scope=effective_scope,
        invoke=invoke,
        display=display,
    ):
        return None
    return limits, round_cap


def _run_rounds(
    *,
    root: Path,
    target: str,
    config: UnifiedConfig,
    pipeline_deps: PipelineDeps | None = None,
    workspace_scope: WorkspaceScope | None,
    policy_bundle: PolicyBundle,
    display: ParallelDisplay | None,
    display_context: DisplayContext | None,
    invoke: ResolutionInvoker | None,
    clock: MonotonicClock,
    stop: RebaseStop | None,
    session: ResolutionSession,
    strategy_history: tuple[str, ...],
    observer: WorktreeConflictObserver | None,
    prompt_materializer: PromptMaterializer | None,
) -> bool:
    from ralph.workspace.scope import WorkspaceScope

    effective_scope = workspace_scope if workspace_scope is not None else WorkspaceScope(root)
    active_observer = observer if observer is not None else GitWorktreeConflictObserver()
    materialize_prompt = (
        prompt_materializer if prompt_materializer is not None else materialize_round_prompt
    )
    wired = _wire_session_resources(
        config=config,
        session=session,
        strategy_history=strategy_history,
        pipeline_deps=pipeline_deps,
        invoke=invoke,
        policy_bundle=policy_bundle,
        display=display,
        effective_scope=effective_scope,
    )
    if wired is None:
        return False
    limits, round_cap = wired
    prepared, early, decision_paths, integration_status = _prepare_conflicted_paths(
        root, stop, session, display, active_observer
    )
    if early is not None:
        return early
    conflicted = prepared
    _announce_declared_decisions(display, _declared_decision_status(root, decision_paths))
    candidates = resolution_chain_agents(policy_bundle)
    if not candidates:
        _record_unconfigured_resolver(session, conflicted, display)
        return False
    if session.started_at is None:
        session.started_at = clock()
    session.unresolved_paths = conflicted
    session.initial_conflicted_count = len(conflicted)
    runner = invoke or _default_invoker(
        config=config,
        pipeline_deps=pipeline_deps,
        workspace_scope=effective_scope,
        policy_bundle=policy_bundle,
        display=display,
        display_context=display_context,
        limits=limits,
        round_cap=round_cap,
        clock=clock,
        session=session,
        stop=stop,
        root=root,
        target=target,
        require_completion_evidence=bool(decision_paths),
    )

    entry_scope = (
        f"{len(conflicted)} resolvable; {_status_scope(integration_status)}"
        if integration_status is not None
        else f"{len(conflicted)} conflicted file(s)"
    )
    emit_conflict_phase_line(
        display,
        f"entering rebase conflict resolution for '{target}' ({entry_scope})"
        + (f" replaying {stop.sha[:8]} {stop.subject}" if stop is not None else ""),
    )
    present_at_entry = frozenset(
        path for path in conflicted if active_observer.path_exists(root / path)
    )
    substantive_at_entry = frozenset(
        path for path in present_at_entry if not active_observer.is_effectively_empty(root / path)
    )
    declared = open_declaration(root, conflicted, decided_by_presence=decision_paths)
    conflict = describe_conflict(
        root, target, conflicted, replayed_sha=stop.sha if stop is not None else None
    )
    if session.rounds_spent == 0:
        take_resolver_summaries(effective_scope.root)
    resolved = _execute_round_loop(
        root,
        target,
        runner,
        candidates,
        session,
        display,
        conflicted,
        decision_paths,
        present_at_entry,
        substantive_at_entry,
        round_cap,
        clock,
        stop,
        strategy_history,
        policy_bundle,
        active_observer,
        materialize_prompt,
        declared,
    )
    if resolved:
        _report_accepted_deletions(declared, display, target, rebasing=stop is not None)
        remember_resolved_conflict(
            effective_scope.root, conflict, take_resolver_summaries(effective_scope.root)
        )
        return True
    unresolved = session.unresolved_paths
    session.halt_reason = _resolution_halt_reason(session, unresolved)
    emit_conflict_phase_line(
        display,
        "abandoning conflict resolution; " + session.halt_reason,
    )
    return False


def _report_accepted_deletions(
    declared: DeclaredDeletions | None,
    display: ParallelDisplay | None,
    target: str,
    *,
    rebasing: bool,
) -> None:
    if declared is None:
        return
    accepted, _refused = declared.judge(tuple(declared.blobs))
    if not accepted:
        return
    try:
        names = version_names(declared.root, target, rebasing=rebasing)
    except GIT_CALL_FAILURES as exc:
        logger.warning("The two sides of the conflict could not be named: {}", exc)
        names = {side: f"version {side}" for side in MAIN_SIDES}
    for line in remember_accepted_deletions(declared, accepted, names):
        emit_conflict_phase_line(display, line)


def _handle_repaired_or_fast_forward(
    action: ResolutionAction,
    attempt: RoundAttempt,
    session: ResolutionSession,
    display: ParallelDisplay | None,
    round_index: int,
    stop: RebaseStop | None,
) -> bool:
    if action == ResolutionAction.ACCEPT_WORKTREE_REPAIR and not (
        attempt.succeeded or session.last_attempt_saw_activity
    ):
        session.terminal_reason = ResolutionTerminationReason.ATTEMPT_FAILED
        return False
    if _escalate_unreachable_remainder(session, display):
        return False
    _emit_success(display, round_index, stop)
    if attempt.agent_name is not None:
        _reset_conflict_success(session, attempt.agent_name)
    return True


def _classify_incomplete_success(
    attempt: RoundAttempt,
    session: ResolutionSession,
    round_index: int,
    candidates: Sequence[str],
    policy_bundle: PolicyBundle,
) -> None:
    if not (attempt.succeeded and session.unresolved_paths and attempt.agent_name is not None):
        return
    logger.warning(
        "conflict_resolution: round {} with '{}' reported success, but unresolved paths remain in worktree",
        round_index,
        attempt.agent_name,
    )
    unresolved_count = len(session.unresolved_paths)
    made_progress = attempt.probe_changed or attempt.count_dropped
    session.terminal_reason = ResolutionTerminationReason.RESOLUTION_INCOMPLETE
    session.last_failure_cause = ResolutionFailureCause.UNRESOLVED_CONFLICT
    from ralph.recovery.conflict_attempt_outcome import ConflictAttemptOutcome

    finalize_resolution_attempt_failure(
        session,
        attempt.agent_name,
        facts=AttemptFacts(
            artifact_valid=False,
            workspace_changed=made_progress,
            unresolved_count=unresolved_count,
        ),
        outcome=(
            ConflictAttemptOutcome.UNRESOLVED_REMAINING
            if made_progress
            else ConflictAttemptOutcome.STALLED_NO_PROGRESS
        ),
        candidates=candidates,
        failed_index=attempt.candidate_offset,
        policy_bundle=policy_bundle,
    )


def _execute_round_loop(
    root: Path,
    target: str,
    runner: ResolutionInvoker,
    candidates: tuple[str, ...],
    session: ResolutionSession,
    display: ParallelDisplay | None,
    conflicted: tuple[str, ...],
    decision_paths: tuple[str, ...],
    present_at_entry: frozenset[str],
    substantive_at_entry: frozenset[str],
    round_cap: int,
    clock: MonotonicClock,
    stop: RebaseStop | None,
    strategy_history: tuple[str, ...],
    policy_bundle: PolicyBundle,
    observer: WorktreeConflictObserver,
    prompt_materializer: PromptMaterializer,
    declared: DeclaredDeletions | None,
) -> bool:
    prompt_path: Path | None = None
    try:
        round_index = session.rounds_spent
        last_invoked_reason: ResolutionTerminationReason | None = session.terminal_reason
        last_invoked_charge: bool = session.charge_conflict_budget
        if round_index >= round_cap:
            _handle_dead_candidate_chain(session, conflicted, display, candidates=candidates)
        while round_index < round_cap:
            if not can_continue_rounds(session, candidates):
                _handle_dead_candidate_chain(session, conflicted, display, candidates=candidates)
                break
            round_index += 1
            _push_round_status(display, root, target, round_index, round_cap, stop)
            prompt_path = prompt_materializer(
                root=root,
                target=target,
                conflicted_paths=conflicted,
                round_index=round_index,
                round_cap=round_cap,
                session=session,
                stop=stop,
                strategy_history=strategy_history,
            )
            if prompt_path is None:
                session.terminal_reason = ResolutionTerminationReason.PROMPT_UNAVAILABLE
                session.last_failure_cause = ResolutionFailureCause.AGENT_FAILURE
                session.halt_reason = _resolution_halt_reason(session, conflicted)
                emit_conflict_phase_line(display, "could not materialize the resolution prompt")
                return False
            attempt_started = clock()
            _reset_round_reporting(session)

            def _unresolved() -> tuple[str, ...]:
                accepted, refused = declared.judge(conflicted) if declared else ({}, {})
                session.refused_deletions = tuple(refused.items())
                return _paths_still_unresolved(
                    root,
                    conflicted,
                    (*decision_paths, *accepted),
                    present_before=present_at_entry,
                    substantive=substantive_at_entry,
                    observer=observer,
                )

            cohort_wait_ms = _wait_for_eligible_agent(session, candidates)

            attempt = _run_one_round(
                runner,
                candidates,
                prompt_path,
                round_index,
                display,
                session,
                policy_bundle,
                round_cap,
                worktree_resolved=lambda: not decision_paths and not session.unresolved_paths,
                observe_unresolved=_unresolved,
                cohort_wait_ms=cohort_wait_ms,
            )
            action = _evaluate_round_attempt(
                attempt,
                session,
                display,
                round_index,
                round_cap,
                attempt_started,
                clock,
                decision_paths,
                candidates=candidates,
                root=root,
            )
            if action in (
                ResolutionAction.PROCEED_TO_FAST_FORWARD,
                ResolutionAction.ACCEPT_WORKTREE_REPAIR,
            ):
                if _handle_repaired_or_fast_forward(
                    action, attempt, session, display, round_index, stop
                ):
                    return True
                break
            if not attempt.invoked:
                if (
                    session.rounds_spent > 0
                    and last_invoked_reason is not None
                    and last_invoked_reason not in _CHAIN_STATE_TERMINATION_REASONS
                ):
                    session.terminal_reason = last_invoked_reason
                    session.charge_conflict_budget = last_invoked_charge
                else:
                    _handle_dead_candidate_chain(
                        session, conflicted, display, candidates=candidates
                    )
                break
            session.rounds_spent = round_index
            last_invoked_reason = session.terminal_reason
            last_invoked_charge = session.charge_conflict_budget
            if action == ResolutionAction.ESCALATE_TO_INTERVENTION:
                _escalate_unreachable_remainder(session, display)
                break
            if not can_continue_rounds(session, candidates):
                _handle_dead_candidate_chain(session, conflicted, display, candidates=candidates)
                break
    finally:
        if prompt_path is not None:
            with contextlib.suppress(OSError):
                prompt_path.unlink()
    return False


def _can_continue_controller_rounds(
    controller: RecoveryController,
    live: Sequence[str],
) -> bool:
    from ralph.recovery.agent_failure_ledger import Cooldown

    if controller.every_agent_cooling_for_no_progress(PHASE_RESOLUTION, live):
        return False
    chain_statuses = controller.chain_eligibility(PHASE_RESOLUTION, live)
    wait_ms = controller.earliest_available_wait_ms(PHASE_RESOLUTION, live)
    provider_fallover_pending = len(live) > 1 and any(
        isinstance(status, Cooldown)
        and status.reason in {"provider_unavailable", "request_rate_limited"}
        for _agent, status in chain_statuses
    )
    return any(status.is_eligible for _agent, status in chain_statuses) or (
        wait_ms > 0 and not provider_fallover_pending
    )


def _ledger_can_continue(
    ledger: AgentFailureLedger,
    live: list[str],
    rounds_spent: int,
) -> bool:
    if rounds_spent == 0:
        return (
            ledger.any_eligible(PHASE_RESOLUTION, live)
            or ledger.earliest_wait_ms(PHASE_RESOLUTION, live) > 0
        )
    return ledger.any_eligible(PHASE_RESOLUTION, live)


def can_continue_rounds(session: ResolutionSession, candidates: tuple[str, ...]) -> bool:
    live = list(candidates)
    if not live or (
        isinstance(session.recovery_state, PipelineState)
        and session.recovery_state.phase != PHASE_RESOLUTION
    ):
        return False
    controller = session.recovery_controller
    if controller is not None:
        return _can_continue_controller_rounds(controller, live)
    ledger = session_ledger(session)
    if ledger is not None:
        return _ledger_can_continue(ledger, live, session.rounds_spent)
    return False


def _wait_for_eligible_agent(
    session: ResolutionSession,
    candidates: Sequence[str],
) -> int:
    from ralph.pipeline import run_loop
    from ralph.pipeline.cooldown_wait_context import CooldownWaitContext

    controller = session.recovery_controller
    if controller is None:
        return 0
    wait_ms = controller.earliest_available_wait_ms(PHASE_RESOLUTION, list(candidates))
    if wait_ms <= 0:
        return 0
    tracked = session.recovery_state
    state = tracked if isinstance(tracked, PipelineState) else PipelineState(phase=PHASE_RESOLUTION)

    state = run_loop.handle_cooldown_delay(
        state.copy_with(last_retry_delay_ms=wait_ms),
        CooldownWaitContext(sleep=_sleep_seconds, controller=controller),
    )
    controller.prune_expired()
    if isinstance(tracked, PipelineState):
        session.recovery_state = state.clear_waiting() if state.is_waiting_state else state
    return wait_ms


def _record_unconfigured_resolver(
    session: ResolutionSession,
    conflicted: tuple[str, ...],
    display: ParallelDisplay | None,
) -> None:
    session.terminal_reason = ResolutionTerminationReason.NO_RESOLVER_CONFIGURED
    session.last_failure_cause = ResolutionFailureCause.AGENT_FAILURE
    session.unresolved_paths = conflicted
    session.initial_conflicted_count = len(conflicted)
    session.halt_reason = _resolution_halt_reason(session, conflicted)
    emit_conflict_phase_line(display, "no agent bound to the rebase-conflict-resolution drain")


def _dead_chain_reason(
    live_candidates: Sequence[str],
    controller: RecoveryController | None,
    ledger: AgentFailureLedger | None = None,
) -> ResolutionTerminationReason:
    wait: int | None = None
    if controller is not None:
        wait = controller.earliest_eligible_wait_ms(PHASE_RESOLUTION, list(live_candidates))
    elif ledger is not None:
        wait = ledger.earliest_wait_ms(PHASE_RESOLUTION, list(live_candidates))
    if wait is None:
        return ResolutionTerminationReason.NO_RUNNABLE_CANDIDATE
    if wait > 0:
        return ResolutionTerminationReason.CANDIDATE_UNAVAILABLE
    return ResolutionTerminationReason.NO_RUNNABLE_CANDIDATE


def _agent_cooldown_detail(
    agent: str,
    ledger: AgentFailureLedger | None,
    controller: RecoveryController | None,
) -> str | None:
    if controller is not None:
        snap = controller.unavailability_store.snapshot()
        u_reasons = snap.get("unavailability_reasons", {})
        expiries = snap.get("unavailable_until_epoch_ms", {})
        if isinstance(u_reasons, dict) and agent in u_reasons:
            expiry = expiries.get(agent) if isinstance(expiries, dict) else None
            until = (
                datetime.fromtimestamp(expiry / 1000, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
                if isinstance(expiry, int)
                else "its recorded expiry"
            )
            return f"cooldown {u_reasons[agent] or 'cooldown'} until {until}"
    elif ledger is not None:
        reason = ledger.failure_reason(PHASE_RESOLUTION, agent)
        if reason:
            wait_ms = ledger.earliest_wait_ms(PHASE_RESOLUTION, [agent])
            return f"cooldown {reason}, expires in {max(wait_ms, 0) // 1000}s"
    return None


def _handle_dead_candidate_chain(
    session: ResolutionSession,
    conflicted: tuple[str, ...],
    display: ParallelDisplay | None,
    candidates: Sequence[str] = (),
) -> None:
    from ralph.pipeline.conflict_resolution._operator_command import operator_command_for_paths

    controller = session.recovery_controller
    ledger = session.ledger
    paths = tuple(session.unresolved_paths or conflicted)
    if session.initial_conflicted_count is None:
        session.initial_conflicted_count = len(paths)
    session.unresolved_paths = paths

    live_candidates = list(candidates)

    if (
        session.terminal_reason in _CHAIN_STATE_TERMINATION_REASONS
        or session.terminal_reason is None
    ):
        session.terminal_reason = _dead_chain_reason(
            live_candidates,
            controller,
            ledger,
        )

    if session.last_failure_cause == ResolutionFailureCause.NONE:
        session.last_failure_cause = ResolutionFailureCause.AGENT_FAILURE

    if session.terminal_reason == ResolutionTerminationReason.CANDIDATE_UNAVAILABLE:
        emit_conflict_phase_line(
            display,
            "all resolution candidates are unavailable or on cooldown; conflict resolution remains pending",
        )
    elif session.terminal_reason == ResolutionTerminationReason.NO_RUNNABLE_CANDIDATE:
        summary = resolver_cooldown_summary(
            [(agent, _agent_cooldown_detail(agent, ledger, controller)) for agent in candidates]
        )
        paths_str = ", ".join(paths)
        cmd = operator_command_for_paths(paths)
        msg = (
            f"{ResolutionTerminationReason.NO_RUNNABLE_CANDIDATE.value}: "
            f"{summary}; conflict on {paths_str}; resume point: {cmd}"
        )
        session.operator_action_message = msg
        emit_conflict_phase_line(display, msg)
    else:
        emit_conflict_phase_line(
            display,
            "every resolution candidate is a dead tool surface; no further round can spend one",
        )


def _escalate_unreachable_remainder(
    session: ResolutionSession, display: ParallelDisplay | None
) -> bool:
    if not session.out_of_reach_paths:
        return False
    session.terminal_reason = ResolutionTerminationReason.OUT_OF_REACH
    session.unresolved_paths = session.out_of_reach_paths
    if session.initial_conflicted_count is None:
        session.initial_conflicted_count = len(session.unresolved_paths)
    paths = ", ".join(session.out_of_reach_paths)
    msg = (
        session.operator_action_message
        if session.operator_action_message and "resume point:" in session.operator_action_message
        else (
            session.halt_reason
            if session.halt_reason and "resume point:" in session.halt_reason
            else out_of_reach_escalation_message(session.out_of_reach_paths)
        )
    )
    session.halt_reason = msg
    session.operator_action_message = msg
    emit_conflict_phase_line(
        display,
        f"the resolvable conflicts are repaired, but no resolver can repair {paths}",
    )
    return True
