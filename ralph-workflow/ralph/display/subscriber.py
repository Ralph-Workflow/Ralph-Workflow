from __future__ import annotations

import threading
import time
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from queue import Full, Queue
from typing import TYPE_CHECKING

from loguru import logger

from ralph.display.artifact_reader import (
    PlanSummary,
    plan_artifact_path,
    read_latest_analysis_decision,
    read_plan_artifact,
)
from ralph.display.lifecycle_filter import is_bare_lifecycle
from ralph.display.prompt_reader import find_prompt_path, read_prompt_preview
from ralph.display.snapshot import PipelineSnapshot, SnapshotContext, snapshot_from_state
from ralph.policy.models import ROLE_REVIEW
from ralph.process.manager import get_process_manager

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ralph.display._waiting_report import WaitingReport
    from ralph.pipeline.state import PipelineState
    from ralph.policy.models import PipelinePolicy


_DECISION_LOG_MAX = 16


_logger = logger


@dataclass
class _VisibleActivityState:
    active_agent: str | None = None
    active_tool: str | None = None
    active_path: str | None = None
    active_unit_id: str | None = None
    active_workdir: str | None = None
    active_command: str | None = None
    active_pattern: str | None = None
    active_tool_repeat: int = 0
    last_tool_identity: tuple[str | None, ...] | None = None
    last_tool_repeat: int = 0
    last_activity_line: str | None = None
    last_activity_path: str | None = None
    waiting_status_line: str | None = None


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


class PipelineSubscriber:
    def __init__(
        self,
        *,
        queue: Queue[PipelineSnapshot],
        workspace_root: Path,
        run_id: str,
        _prompt_reader: Callable[[Path], tuple[str, ...]] = read_prompt_preview,
        _prompt_path_finder: Callable[[Path], Path | None] = find_prompt_path,
        _plan_reader: Callable[[Path], PlanSummary | None] = read_plan_artifact,
        _plan_marker_reader: Callable[[Path], int | None] | None = None,
        on_snapshot: Callable[[PipelineSnapshot], None] | None = None,
        pipeline_policy: PipelinePolicy | None = None,
        watchdog_attention_sink: Callable[[str | None], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._clock = clock
        self._queue = queue
        self._run_id = run_id
        self._workspace_root = workspace_root
        self._lock = threading.Lock()
        self._on_snapshot = on_snapshot
        self._pipeline_policy: PipelinePolicy | None = pipeline_policy
        self._plan_reader = _plan_reader
        self._plan_marker_reader = _plan_marker_reader
        self._watchdog_attention_sink: Callable[[str | None], None] | None = watchdog_attention_sink
        self._watchdog_attention_sink_lock = threading.Lock()

        prompt_path = _prompt_path_finder(workspace_root)
        self._prompt_path: str | None = str(prompt_path) if prompt_path is not None else None
        self._prompt_preview: tuple[str, ...] = (
            _prompt_reader(prompt_path) if prompt_path is not None else ()
        )

        plan = self._plan_reader(workspace_root) or PlanSummary()
        self._plan_summary: str | None = plan.summary
        self._plan_scope_items: tuple[str, ...] = plan.scope_items
        self._plan_total_steps: int = plan.total_steps
        self._plan_risks: tuple[str, ...] = plan.risks_mitigations
        self._last_plan_refresh_marker: int | None = self._plan_refresh_marker()

        self._previous_phase: str | None = None
        self._activity = _VisibleActivityState()
        self._waiting_reports: dict[int, WaitingReport] = {}
        self._shown_wait: WaitingReport | None = None
        self._analysis_phase: str | None = None
        self._analysis_decision: str | None = None
        self._analysis_reason: str | None = None
        self._decision_log: list[tuple[str, str, str, str]] = []
        self._mcp_restart_count: int = 0
        self._last_state: PipelineState | None = None
        self._snapshot_cache_state: PipelineState | None = None
        self._snapshot_cache: PipelineSnapshot | None = None

    @property
    def queue(self) -> Queue[PipelineSnapshot]:
        return self._queue

    def _invalidate_snapshot_cache_locked(self) -> None:
        self._snapshot_cache_state = None
        self._snapshot_cache = None

    @property
    def decision_log(self) -> tuple[tuple[str, str, str, str], ...]:
        with self._lock:
            return tuple(self._decision_log)

    @property
    def plan_risks(self) -> tuple[str, ...]:
        with self._lock:
            return self._plan_risks

    @property
    def last_state(self) -> PipelineState | None:
        with self._lock:
            return self._last_state

    @property
    def run_id(self) -> str:
        return self._run_id

    @property
    def pipeline_policy(self) -> PipelinePolicy | None:
        return self._pipeline_policy

    def use_policy(self, policy: PipelinePolicy) -> None:
        with self._lock:
            self._pipeline_policy = policy
            self._invalidate_snapshot_cache_locked()

    @property
    def last_tool_name(self) -> str | None:
        with self._lock:
            return self._activity.active_tool

    @property
    def last_tool_path(self) -> str | None:
        with self._lock:
            return self._activity.active_path

    @property
    def waiting_status_line(self) -> str | None:
        with self._lock:
            return self._activity.waiting_status_line

    @property
    def waiting_detail(self) -> str | None:
        with self._lock:
            shown = self._shown_wait
            return None if shown is None else shown.status_detail(self._clock())

    @property
    def _active_agent(self) -> str | None:
        return self._activity.active_agent

    @property
    def _active_tool(self) -> str | None:
        return self._activity.active_tool

    @property
    def _active_path(self) -> str | None:
        return self._activity.active_path

    @property
    def _active_unit_id(self) -> str | None:
        return self._activity.active_unit_id

    @property
    def _active_workdir(self) -> str | None:
        return self._activity.active_workdir

    @property
    def _active_command(self) -> str | None:
        return self._activity.active_command

    @property
    def _active_pattern(self) -> str | None:
        return self._activity.active_pattern

    @property
    def _active_tool_repeat(self) -> int:
        return self._activity.active_tool_repeat

    @property
    def _last_activity_line(self) -> str | None:
        return self._activity.last_activity_line

    @property
    def _waiting_status_line(self) -> str | None:
        return self._activity.waiting_status_line

    def notify(self, state: PipelineState) -> None:
        snapshot: PipelineSnapshot | None = None
        with self._lock:
            self._refresh_plan_from_disk_locked(state)
            if (
                self._last_state is state
                and self._snapshot_cache_state is state
                and self._snapshot_cache is not None
            ):
                snapshot = self._snapshot_cache
            else:
                self._record_state_transitions_locked(state)
                self._refresh_analysis_for_phase_change_locked(state)
                self._activity.active_agent = state.current_agent() or self._activity.active_agent
                self._last_state = state
                snapshot = self._build_snapshot_locked(state)
        if snapshot is not None:
            self._publish(snapshot)

    def build_snapshot(self, state: PipelineState) -> PipelineSnapshot | None:
        with self._lock:
            return self._build_snapshot_locked(state)

    def record_activity(
        self,
        *,
        unit_id: str,
        line: str,
        agent_name: str = "",
        tool_name: str | None = None,
        path: str | None = None,
        workdir: str | None = None,
        command: str | None = None,
        pattern: str | None = None,
        arguments: str | None = None,
    ) -> None:
        with self._lock:
            self._invalidate_snapshot_cache_locked()
            self._activity.active_unit_id = unit_id
            self._activity.active_agent = agent_name or self._activity.active_agent
            if tool_name is not None:
                self._activity.active_tool = tool_name
            self._activity.last_activity_path = path or None
            if tool_name is not None or self._activity.active_tool is None:
                self._activity.active_path = path or None
            if workdir or tool_name is not None:
                self._activity.active_workdir = workdir or None
            if command or tool_name is not None:
                self._activity.active_command = command or None
            if pattern or tool_name is not None:
                self._activity.active_pattern = pattern or None
            if tool_name is not None:
                identity = (
                    self._activity.active_tool,
                    self._activity.active_path,
                    self._activity.active_workdir,
                    self._activity.active_command,
                    self._activity.active_pattern,
                    arguments,
                )
                same_call = identity == self._activity.last_tool_identity
                self._activity.last_tool_repeat = (
                    self._activity.last_tool_repeat + 1 if same_call else 1
                )
                self._activity.last_tool_identity = identity
            self._activity.active_tool_repeat = (
                0 if tool_name is None else self._activity.last_tool_repeat
            )
            if line and not is_bare_lifecycle(line):
                self._activity.last_activity_line = line
            snapshot = self._build_snapshot_locked(self._last_state)
        if snapshot is not None:
            self._publish(snapshot)

    def record_waiting_status(
        self,
        event: object,
        *,
        unit_id: str | None = None,
        agent_name: str | None = None,
    ) -> None:
        from ralph.agents.idle_watchdog import WaitingStatusEvent, WaitingStatusKind
        from ralph.display._waiting_report import WaitingReport

        if not isinstance(event, WaitingStatusEvent):
            return
        snapshots_to_publish: list[PipelineSnapshot] = []
        sink_value: str | None = None
        with self._lock:
            self._invalidate_snapshot_cache_locked()
            if unit_id is not None:
                self._activity.active_unit_id = unit_id
            if agent_name is not None:
                self._activity.active_agent = agent_name
            report = self._waiting_reports.setdefault(event.invocation_id, WaitingReport())
            line = report.line_for(event, self._activity.active_agent)
            if line is not None:
                self._activity.waiting_status_line = line
            sink_value = report.attention(event, self._clock())
            self._shown_wait = report
            if line is not None and (
                event.kind == WaitingStatusKind.HARD_STOP
                or (event.kind == WaitingStatusKind.SUSPECTED_FROZEN and sink_value == "stalled")
            ):
                self._append_decision_log_locked(
                    phase=self._previous_phase or "unknown",
                    decision=event.kind.name,
                    reason=line,
                )
            snapshot = self._build_snapshot_locked(self._last_state)
            if snapshot is not None:
                snapshots_to_publish.append(snapshot)
            if report.is_done_after(event):
                del self._waiting_reports[event.invocation_id]
            if event.kind == WaitingStatusKind.EXITED and not report.stopped:
                self._activity.waiting_status_line = None
                cleared = self._build_snapshot_locked(self._last_state)
                if cleared is not None:
                    snapshots_to_publish.append(cleared)
        self._show_attention(sink_value)
        for s in snapshots_to_publish:
            self._publish(s)

    def begin_invocation(self) -> None:
        with self._lock:
            self._invalidate_snapshot_cache_locked()
            self._activity.waiting_status_line = None
            self._shown_wait = None
        self._show_attention(None)

    def _show_attention(self, value: str | None) -> None:
        if self._watchdog_attention_sink is None:
            return
        try:
            self._watchdog_attention_sink(value)
        except (OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError) as exc:
            _logger.warning(
                f"watchdog attention sink raised: snapshot path remains intact ({exc!r})"
            )

    def set_watchdog_attention_sink(self, sink: Callable[[str | None], None] | None) -> None:
        with self._watchdog_attention_sink_lock:
            self._watchdog_attention_sink = sink

    def record_analysis(self, phase: str, decision: str, reason: str | None = None) -> None:
        with self._lock:
            self._invalidate_snapshot_cache_locked()
            self._analysis_phase = phase
            self._analysis_decision = decision
            self._analysis_reason = reason
            self._append_decision_log_locked(
                phase=phase,
                decision=decision,
                reason=reason or "",
            )
            snapshot = self._build_snapshot_locked(self._last_state)
        if snapshot is not None:
            self._publish(snapshot)

    def record_mcp_restart(self, restart_count: int) -> None:
        with self._lock:
            self._mcp_restart_count = restart_count
            snapshot = self._build_snapshot_locked(self._last_state)
        if snapshot is not None:
            self._publish(snapshot)

    def record_permission_prompt_action(
        self,
        *,
        agent_name: str,
        prompt_summary: str,
        selected_option: str,
    ) -> None:
        line = f"Ralph auto-answered permission prompt: {prompt_summary} → {selected_option}"
        with self._lock:
            self._invalidate_snapshot_cache_locked()
            self._activity.active_agent = agent_name or self._activity.active_agent
            self._activity.last_activity_line = line
            self._append_decision_log_locked(
                phase=self._previous_phase or "unknown",
                decision="permission_prompt_auto_answered",
                reason=f"{prompt_summary} -> {selected_option}",
            )
            snapshot = self._build_snapshot_locked(self._last_state)
        if snapshot is not None:
            self._publish(snapshot)

    def _record_state_transitions_locked(self, state: PipelineState) -> None:
        previous_state = self._last_state
        if previous_state is not None and (
            previous_state.phase != state.phase
            or previous_state.current_agent() != state.current_agent()
        ):
            self._activity = _VisibleActivityState(
                active_agent=self._activity.active_agent,
                waiting_status_line=self._activity.waiting_status_line,
            )
        if (
            previous_state is not None
            and previous_state.last_failure_category == "artifact_validation"
            and state.last_failure_category is None
        ):
            self._activity.last_activity_line = "VALIDATION RECOVERED"
        prev = self._previous_phase
        cur = state.phase
        if prev is None or prev == cur:
            self._previous_phase = cur
            return

        policy = self._pipeline_policy
        prev_def = policy.phases[prev] if policy and prev in policy.phases else None
        prev_role = prev_def.role if prev_def is not None else None
        cur_role = policy.phases[cur].role if policy and cur in policy.phases else None

        if prev_def is not None and prev_role == "analysis":
            decision = "proceed" if cur == prev_def.transitions.on_success else "revise"
            self._append_decision_log_locked(
                phase=prev,
                decision=decision,
                reason=f"-> {cur}",
            )
        elif prev_role == ROLE_REVIEW:
            decision = "revise" if cur_role == "execution" else "proceed"
            self._append_decision_log_locked(
                phase=prev,
                decision=decision,
                reason=f"-> {cur}",
            )
        elif cur_role == "terminal":
            cur_def = policy.phases[cur] if policy and cur in policy.phases else None
            terminal_outcome = cur_def.terminal_outcome if cur_def else None
            decision = terminal_outcome or cur
            self._append_decision_log_locked(
                phase=cur,
                decision=decision,
                reason=state.last_error or "",
            )

        if (
            self._last_state is not None
            and self._last_state.pr_url is None
            and state.pr_url is not None
        ):
            self._append_decision_log_locked(
                phase=state.phase,
                decision="pr_opened",
                reason=state.pr_url,
            )

        self._previous_phase = cur

    def _refresh_plan_from_disk_locked(self, state: PipelineState) -> None:
        del state
        marker = self._plan_refresh_marker()
        if marker == self._last_plan_refresh_marker:
            return
        self._invalidate_snapshot_cache_locked()
        plan = self._plan_reader(self._workspace_root) or PlanSummary()
        self._plan_summary = plan.summary
        self._plan_scope_items = plan.scope_items
        self._plan_total_steps = plan.total_steps
        self._plan_risks = plan.risks_mitigations
        self._last_plan_refresh_marker = marker
        self._snapshot_cache_state = None
        self._snapshot_cache = None

    def _plan_refresh_marker(self) -> int | None:
        if self._plan_marker_reader is not None:
            return self._plan_marker_reader(self._workspace_root)
        plan_path = plan_artifact_path(self._workspace_root)
        try:
            return plan_path.stat().st_mtime_ns
        except OSError:
            return None

    def _refresh_analysis_for_phase_change_locked(self, state: PipelineState) -> None:
        prev = self._previous_phase
        cur = state.phase
        if prev == cur:
            return
        policy = self._pipeline_policy
        for phase_name in (cur, prev):
            if phase_name is None:
                continue
            phase_def = policy.phases.get(phase_name) if policy else None
            if phase_def is not None and phase_def.role == "analysis":
                summary = read_latest_analysis_decision(self._workspace_root, phase_name)
                if summary is not None:
                    self._analysis_phase = phase_name
                    self._analysis_decision = summary.decision
                    self._analysis_reason = summary.reason
                    self._snapshot_cache_state = None
                    self._snapshot_cache = None

    def _append_decision_log_locked(
        self,
        *,
        phase: str,
        decision: str,
        reason: str,
    ) -> None:
        self._invalidate_snapshot_cache_locked()
        self._decision_log.append((phase, decision, reason, _now_iso()))
        if len(self._decision_log) > _DECISION_LOG_MAX:
            self._decision_log = self._decision_log[-_DECISION_LOG_MAX:]

    def _build_snapshot_locked(
        self,
        state: PipelineState | None,
    ) -> PipelineSnapshot | None:
        if state is None:
            return None
        if self._snapshot_cache_state is state and self._snapshot_cache is not None:
            return self._snapshot_cache
        snapshot = snapshot_from_state(
            state,
            SnapshotContext(
                prompt_path=self._prompt_path,
                prompt_preview=self._prompt_preview,
                run_id=self._run_id,
                pipeline_policy=self._pipeline_policy,
                plan_summary=self._plan_summary,
                plan_scope_items=self._plan_scope_items,
                plan_total_steps=self._plan_total_steps,
                plan_risks=self._plan_risks,
                active_agent=self._activity.active_agent,
                active_tool=self._activity.active_tool,
                active_path=self._activity.active_path,
                active_unit_id=self._activity.active_unit_id,
                active_workdir=self._activity.active_workdir,
                active_command=self._activity.active_command,
                active_pattern=self._activity.active_pattern,
                last_activity_path=self._activity.last_activity_path,
                active_tool_repeat=self._activity.active_tool_repeat,
                last_activity_line=self._activity.last_activity_line,
                waiting_status_line=self._activity.waiting_status_line,
                analysis_phase=self._analysis_phase,
                analysis_decision=self._analysis_decision,
                analysis_reason=self._analysis_reason,
                decision_log=tuple(self._decision_log),
                mcp_restart_count=self._mcp_restart_count,
                active_process_labels=tuple(
                    r.label for r in get_process_manager().list_active() if r.label is not None
                ),
            ),
        )
        self._snapshot_cache_state = state
        self._snapshot_cache = snapshot
        return snapshot

    def _publish(self, snapshot: PipelineSnapshot) -> None:
        if self._on_snapshot is not None:
            try:
                self._on_snapshot(snapshot)
            except (OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError) as exc:
                logger.bind(event="subscriber_callback_error").error(
                    "callback failed: {err}", err=exc
                )
        self._enqueue(snapshot)

    def _enqueue(self, snapshot: PipelineSnapshot) -> None:
        with suppress(Full):
            self._queue.put_nowait(snapshot)


__all__ = ["PipelineSubscriber"]
