from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, cast

from ralph.agents.execution_state import AgentExecutionState
from ralph.agents.idle_watchdog._sanitize import _sanitize_subagent_description
from ralph.agents.idle_watchdog._shown_wait import ShownWait
from ralph.agents.idle_watchdog._stop_limit import (
    StopLimit,
    first_waiting_limit,
    shows_work,
    stuck_job_ceiling_applies,
)
from ralph.agents.idle_watchdog._timeout_profile import TimeoutProfile
from ralph.agents.idle_watchdog.waiting_status_kind import WaitingStatusKind
from ralph.agents.idle_watchdog.watchdog_fire_reason import WatchdogFireReason
from ralph.agents.idle_watchdog.watchdog_verdict import WatchdogVerdict
from ralph.process.child_liveness import AliveBy

if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.agents.idle_watchdog.corroboration_snapshot import CorroborationSnapshot
    from ralph.agents.idle_watchdog.idle_watchdog import IdleWatchdog


def effective_waiting_ceiling(
    self: IdleWatchdog,
    corroboration: CorroborationSnapshot,
) -> float:
    alive_by = corroboration.alive_by
    _effective = self._config.max_waiting_on_child_seconds
    if alive_by is None:
        return _effective
    if alive_by == AliveBy.FRESH_PROGRESS:
        return _effective
    _os_desc_only = alive_by == AliveBy.OS_DESCENDANT_ONLY_STALE_PROGRESS
    if _os_desc_only and self._config.os_descendant_only_ceiling_seconds is not None:
        if self._config.max_waiting_on_child_no_progress_seconds is not None:
            _effective = min(
                self._config.os_descendant_only_ceiling_seconds,
                self._config.max_waiting_on_child_no_progress_seconds,
            )
        else:
            _effective = self._config.os_descendant_only_ceiling_seconds
    elif (
        self._config.max_waiting_on_child_no_progress_seconds is not None
        and alive_by in self._NON_PROGRESS_ALIVE_BY_VALUES
    ):
        _effective = self._config.max_waiting_on_child_no_progress_seconds
    return _effective


def effective_ceiling_label(
    self: IdleWatchdog,
    corroboration: CorroborationSnapshot,
    effective_ceiling: float,
) -> str:
    alive_by = corroboration.alive_by
    if alive_by is None:
        return "standard"
    if alive_by == AliveBy.FRESH_PROGRESS:
        return "standard"
    if (
        alive_by == AliveBy.OS_DESCENDANT_ONLY_STALE_PROGRESS
        and self._config.os_descendant_only_ceiling_seconds is not None
        and effective_ceiling == self._config.os_descendant_only_ceiling_seconds
    ):
        return "os_descendant_only"
    if effective_ceiling < self._config.max_waiting_on_child_seconds:
        return "no_progress"
    return "standard"


def compute_effective_suspect(
    self: IdleWatchdog,
    alive_by: AliveBy | None,
    candidate_total: float,
) -> tuple[float | None, str]:
    if self._config.suspect_waiting_on_child_seconds is None:
        return None, "standard"
    _os_desc_only = alive_by == AliveBy.OS_DESCENDANT_ONLY_STALE_PROGRESS
    if _os_desc_only and self._config.os_descendant_only_suspect_seconds is not None:
        eff = min(
            self._config.suspect_waiting_on_child_seconds,
            self._config.os_descendant_only_suspect_seconds,
        )
        return eff, "os_descendant_only"
    return self._config.suspect_waiting_on_child_seconds, "standard"


def _enter_waiting_branch(
    self: IdleWatchdog, now: float, idle_elapsed: float, corroboration: CorroborationSnapshot
) -> None:
    self._entry_corroboration = corroboration
    self._waiting_on_child_started_at = now
    self._suspicion_announced_for_run = False
    self._log.debug(
        "idle watchdog: entering WAITING_ON_CHILD deferral idle_elapsed={}s cumulative={}s",
        round(idle_elapsed, 1),
        round(self._cumulative_waiting_on_child_seconds, 1),
    )
    entry_ceiling = self._effective_waiting_ceiling(self._entry_corroboration)
    limit = first_waiting_limit(
        self,
        now=now,
        charged_seconds=(
            self._cumulative_waiting_on_child_seconds - self._progress_backed_waiting_seconds
        ),
        effective_ceiling=entry_ceiling,
        corroboration=self._entry_corroboration,
    )
    _show_wait(self, now, corroboration, entry_ceiling, limit)


def _show_wait(
    self: IdleWatchdog,
    now: float,
    corroboration: CorroborationSnapshot,
    ceiling: float,
    limit: StopLimit,
) -> None:
    shown = self._shown_wait
    if shown is not None and shown.paused_at is None:
        return
    since = self._last_lead_activity if shown is None else shown.since
    self._shown_wait = ShownWait(since, corroboration.working_child_count > 0)
    self._last_waiting_status_at = now
    self._emit(
        WaitingStatusKind.ENTERED,
        current_run_seconds=0.0,
        idle_elapsed=now - self._last_activity,
        ceiling_seconds=ceiling,
        diagnostic={
            **self._build_corroboration_diag(corroboration),
            "working_child_count": corroboration.working_child_count,
            **limit.diagnostic(),
        },
    )


def end_shown_wait(self: IdleWatchdog, now: float, *, is_over: bool) -> None:
    shown = self._shown_wait
    may_resume = shown is not None and shown.children_work and not is_over
    if shown is None or (may_resume and shown.paused_at is not None):
        return
    if may_resume:
        shown.paused_at = now
    counted_since = self._waiting_on_child_started_at
    self._emit(
        WaitingStatusKind.EXITED,
        current_run_seconds=0.0 if counted_since is None else max(0.0, now - counted_since),
        idle_elapsed=max(0.0, now - self._last_activity),
        may_resume=may_resume,
    )
    self._last_waiting_status_at = None
    if not may_resume:
        self._shown_wait = None


def _classify_quiet_state(
    self: IdleWatchdog,
    classify_quiet: Callable[[], AgentExecutionState],
) -> AgentExecutionState:
    try:
        return classify_quiet()
    except (OSError, RuntimeError, ValueError, AttributeError):
        return AgentExecutionState.WAITING_ON_CHILD


def _handle_non_waiting_branch(
    self: IdleWatchdog,
    now: float,
    idle_elapsed: float,
) -> WatchdogVerdict:
    self._accumulate_waiting_run(now, is_over=True)
    if self._channel_evidence_active(now):
        return self._handle_evidence_deferral(now, idle_elapsed)
    return self._handle_active_branch(now)


def _build_hard_stop_diag(
    self: IdleWatchdog,
    *,
    now: float,
    current_run_elapsed: float,
    idle_elapsed: float,
    candidate_total: float,
    effective_ceiling: float,
    effective_suspect: float | None,
    current_corr: CorroborationSnapshot,
    extra_ceiling_key: str | None = None,
    extra_ceiling_value: float | None = None,
) -> dict[str, object]:
    corr_diag = self._build_corroboration_diag(current_corr)
    corr_diag["evidence"] = self._build_evidence_string(corr_diag)
    diag: dict[str, object] = {
        "cumulative": round(candidate_total, 1),
        "run_elapsed": round(current_run_elapsed, 1),
        "idle_elapsed": round(idle_elapsed, 1),
        "effective_ceiling": effective_ceiling,
        "effective_ceiling_label": self._effective_ceiling_label(current_corr, effective_ceiling),
    }
    diag.update(
        StopLimit(
            WatchdogFireReason.CHILDREN_PERSIST_TOO_LONG,
            candidate_total,
            effective_ceiling if extra_ceiling_value is None else extra_ceiling_value,
        ).diagnostic()
    )
    if extra_ceiling_key is not None:
        diag[extra_ceiling_key] = extra_ceiling_value
    if effective_suspect is not None:
        diag["suspect_threshold"] = effective_suspect
    for key, value in corr_diag.items():
        if key not in diag:
            diag[key] = value
    evidence_block, _freshest_age = self._build_evidence_summary_diag(now)
    for ev_key, ev_value in evidence_block.items():
        if ev_key not in diag:
            diag[ev_key] = ev_value
    return diag


def _handle_stuck_job_ceiling(
    self: IdleWatchdog,
    *,
    now: float,
    idle_elapsed: float,
    current_run_elapsed: float,
    candidate_total: float,
    effective_ceiling: float,
    effective_suspect: float | None,
    current_corr: CorroborationSnapshot,
) -> WatchdogVerdict | None:
    if not (
        self._config.stuck_job_sub_ceiling_seconds is not None
        and stuck_job_ceiling_applies(self, current_corr)
        and candidate_total >= self._config.stuck_job_sub_ceiling_seconds
    ):
        return None
    gate_verdict = self._gate_fire(
        WatchdogFireReason.CHILDREN_PERSIST_TOO_LONG,
        now=now,
        idle_elapsed=idle_elapsed,
        corroboration=current_corr,
    )
    if gate_verdict == WatchdogVerdict.CONTINUE:
        return WatchdogVerdict.CONTINUE
    self._last_fire_reason = WatchdogFireReason.CHILDREN_PERSIST_TOO_LONG
    diag = _build_hard_stop_diag(
        self,
        now=now,
        current_run_elapsed=current_run_elapsed,
        idle_elapsed=idle_elapsed,
        candidate_total=candidate_total,
        effective_ceiling=effective_ceiling,
        effective_suspect=effective_suspect,
        current_corr=current_corr,
        extra_ceiling_key="stuck_job_sub_ceiling_seconds",
        extra_ceiling_value=self._config.stuck_job_sub_ceiling_seconds,
    )
    self._set_stall(active=True, now=now, idle_elapsed=idle_elapsed)
    self._emit(
        WaitingStatusKind.HARD_STOP,
        current_run_seconds=current_run_elapsed,
        idle_elapsed=idle_elapsed,
        ceiling_seconds=self._config.stuck_job_sub_ceiling_seconds,
        suspect_threshold_seconds=effective_suspect,
        diagnostic=cast("dict[str, str | int | float | bool | list[object]]", diag),
    )
    self._log.warning(
        "idle watchdog: FIRE reason={} idle_elapsed={}s cumulative_waiting={}s"
        " stuck_job_sub_ceiling={}s alive_by={}",
        WatchdogFireReason.CHILDREN_PERSIST_TOO_LONG,
        round(idle_elapsed, 1),
        round(candidate_total, 1),
        self._config.stuck_job_sub_ceiling_seconds,
        current_corr.alive_by,
    )
    return WatchdogVerdict.FIRE


def _handle_effective_ceiling(
    self: IdleWatchdog,
    *,
    now: float,
    idle_elapsed: float,
    current_run_elapsed: float,
    candidate_total: float,
    effective_ceiling: float,
    effective_suspect: float | None,
    current_corr: CorroborationSnapshot,
) -> WatchdogVerdict | None:
    if candidate_total < effective_ceiling:
        return None
    if self._config.profile == TimeoutProfile.ACTIVITY_ONLY:
        return WatchdogVerdict.CONTINUE
    self._last_fire_reason = WatchdogFireReason.CHILDREN_PERSIST_TOO_LONG
    diag = _build_hard_stop_diag(
        self,
        now=now,
        current_run_elapsed=current_run_elapsed,
        idle_elapsed=idle_elapsed,
        candidate_total=candidate_total,
        effective_ceiling=effective_ceiling,
        effective_suspect=effective_suspect,
        current_corr=current_corr,
    )
    self._set_stall(active=True, now=now, idle_elapsed=idle_elapsed)
    self._emit(
        WaitingStatusKind.HARD_STOP,
        current_run_seconds=current_run_elapsed,
        idle_elapsed=idle_elapsed,
        ceiling_seconds=effective_ceiling,
        suspect_threshold_seconds=effective_suspect,
        diagnostic=cast("dict[str, str | int | float | bool | list[object]]", diag),
    )
    self._log.warning(
        "idle watchdog: FIRE reason={} idle_elapsed={}s cumulative_waiting={}s",
        WatchdogFireReason.CHILDREN_PERSIST_TOO_LONG,
        round(idle_elapsed, 1),
        round(candidate_total, 1),
    )
    return WatchdogVerdict.FIRE


def _announce_suspicion(
    self: IdleWatchdog,
    *,
    now: float,
    idle_elapsed: float,
    current_run_elapsed: float,
    candidate_total: float,
    effective_ceiling: float,
    effective_suspect: float | None,
    suspect_reason: str,
    current_corr: CorroborationSnapshot,
) -> None:
    if effective_suspect is None:
        return
    if self._suspicion_announced_for_run:
        return
    if candidate_total < effective_suspect:
        return
    self._suspicion_announced_for_run = True
    corr_diag = self._build_corroboration_diag(current_corr)
    corr_diag["evidence"] = self._build_evidence_string(corr_diag)
    corr_diag["suspect_reason"] = suspect_reason
    corr_diag["suspect_threshold"] = effective_suspect
    corr_diag["effective_ceiling_label"] = self._effective_ceiling_label(
        current_corr, effective_ceiling
    )
    working_children = max(self._subagent_count_for_heartbeat(), current_corr.working_child_count)
    corr_diag["working_child_count"] = working_children
    corr_diag.update(
        first_waiting_limit(
            self,
            now=now,
            charged_seconds=candidate_total,
            effective_ceiling=effective_ceiling,
            corroboration=current_corr,
        ).diagnostic()
    )
    self._log.log(
        "DEBUG" if shows_work(current_corr.alive_by, working_children) else "WARNING",
        "idle watchdog: SUSPECTED_FROZEN candidate_total={}s suspect={}s ceiling={}s",
        round(candidate_total, 1),
        effective_suspect,
        effective_ceiling,
    )
    self._set_stall(active=True, now=now, idle_elapsed=idle_elapsed)
    self._emit(
        WaitingStatusKind.SUSPECTED_FROZEN,
        current_run_seconds=current_run_elapsed,
        idle_elapsed=idle_elapsed,
        ceiling_seconds=effective_ceiling,
        suspect_threshold_seconds=effective_suspect,
        diagnostic=cast("dict[str, str | int | float | bool | list[object]]", corr_diag),
    )


def _emit_progress_status(
    self: IdleWatchdog,
    *,
    now: float,
    idle_elapsed: float,
    current_run_elapsed: float,
    total_waiting: float,
    charged_waiting: float,
    effective_ceiling: float,
    current_corr: CorroborationSnapshot,
) -> None:
    if (
        self._last_waiting_status_at is not None
        and now - self._last_waiting_status_at < self._config.waiting_status_interval_seconds
    ):
        return
    self._last_waiting_status_at = now
    if self._shown_wait is not None:
        self._shown_wait.children_work = current_corr.working_child_count > 0
    corr_diag = self._build_corroboration_diag(current_corr)
    corr_diag["effective_ceiling"] = effective_ceiling
    corr_diag["effective_ceiling_label"] = self._effective_ceiling_label(
        current_corr, effective_ceiling
    )
    working_children = max(self._subagent_count_for_heartbeat(), current_corr.working_child_count)
    corr_diag["working_child_count"] = working_children
    corr_diag.update(
        first_waiting_limit(
            self,
            now=now,
            charged_seconds=charged_waiting,
            effective_ceiling=effective_ceiling,
            corroboration=current_corr,
        ).diagnostic()
    )
    self._log.debug(
        "idle watchdog: agent waiting on subagent{} for {}s - hard ceiling at {}s alive_by={}",
        f" ({working_children} alive)" if working_children > 0 else "",
        round(total_waiting, 0),
        round(effective_ceiling, 0),
        current_corr.alive_by,
    )
    self._emit(
        WaitingStatusKind.PROGRESS,
        current_run_seconds=current_run_elapsed,
        idle_elapsed=idle_elapsed,
        ceiling_seconds=effective_ceiling,
        diagnostic=cast("dict[str, str | int | float | bool | list[object]]", corr_diag),
    )


def _emit_subagent_progress(
    self: IdleWatchdog,
    *,
    now: float,
    idle_elapsed: float,
    current_run_elapsed: float,
    effective_ceiling: float,
    working_child_count: int,
) -> None:
    live_subagent_count = max(
        self._process_monitor.live_subagent_count() if self._process_monitor is not None else 0,
        working_child_count,
    )
    if self._last_subagent_progress_description is None and live_subagent_count <= 0:
        return
    if (
        self._last_subagent_progress_emit_at is not None
        and (now - self._last_subagent_progress_emit_at)
        < self._config.watchdog_subagent_progress_interval_seconds
    ):
        return
    self._last_subagent_progress_emit_at = now
    subagent_diag: dict[str, object] = {
        "live_subagent_count": live_subagent_count,
        "subagent_progress_count": self._subagent_progress_count,
        "last_subagent_progress_at": self._last_subagent_progress_at,
    }
    if self._last_subagent_progress_description is not None:
        subagent_diag["subagent_activity"] = _sanitize_subagent_description(
            self._last_subagent_progress_description
        )[:200]
    self._emit(
        WaitingStatusKind.SUBAGENT_PROGRESS,
        current_run_seconds=current_run_elapsed,
        idle_elapsed=idle_elapsed,
        ceiling_seconds=effective_ceiling,
        diagnostic=cast(
            "dict[str, str | int | float | bool | list[object]]",
            subagent_diag,
        ),
    )


def _waiting_charged_to_ceiling(
    self: IdleWatchdog,
    total_waiting: float,
    corroboration: CorroborationSnapshot,
) -> float:
    if (
        corroboration.alive_by == AliveBy.FRESH_PROGRESS
        and self._config.max_session_seconds is not None
    ):
        self._progress_backed_waiting_seconds = total_waiting
        self._open_step_waiting_seconds = 0.0
    return total_waiting - self._progress_backed_waiting_seconds


def leave_reported_wait_uncharged(self: IdleWatchdog, now: float) -> None:
    if self._waiting_measured_at is not None:
        self._progress_backed_waiting_seconds += now - self._waiting_measured_at
        self._waiting_measured_at = None


def measure_open_step_wait(self: IdleWatchdog, now: float, *, goes_on: bool) -> None:
    if self._open_step_measured_at is not None:
        self._open_step_waiting_seconds += now - self._open_step_measured_at
    self._open_step_measured_at = now if goes_on else None


def _leave_answered_steps_uncharged(
    self: IdleWatchdog, corroboration: CorroborationSnapshot
) -> None:
    if corroboration.finished_answer_count <= self._finished_answers_seen:
        return
    self._finished_answers_seen = corroboration.finished_answer_count
    self._progress_backed_waiting_seconds += self._open_step_waiting_seconds
    self._open_step_waiting_seconds = 0.0


def show_working_children(self: IdleWatchdog, now: float, idle_timeout: float) -> bool:
    corroboration = self._safe_corroborate()
    if corroboration.working_child_count <= 0:
        return False
    working = replace(corroboration, alive_by=AliveBy.FRESH_PROGRESS)
    lead_silence = now - self._last_lead_activity
    interval = self._config.waiting_status_interval_seconds
    if lead_silence >= idle_timeout:
        _report_working_children(self, now, working)
        return True
    if lead_silence >= interval and corroboration.lead_call_is_open is False:
        _report_wait_that_does_not_count_yet(self, now, working)
        return True
    shown = self._shown_wait
    return shown is not None and shown.may_go_on(now, within_seconds=2 * interval)


def _report_wait_that_does_not_count_yet(
    self: IdleWatchdog, now: float, working: CorroborationSnapshot
) -> None:
    total_waiting = self._cumulative_waiting_on_child_seconds
    charged_waiting = total_waiting - self._progress_backed_waiting_seconds
    ceiling = self._effective_waiting_ceiling(working)
    limit = first_waiting_limit(
        self,
        now=now,
        charged_seconds=charged_waiting,
        effective_ceiling=ceiling,
        corroboration=working,
    )
    _show_wait(self, now, working, ceiling, limit)
    _emit_progress_status(
        self,
        now=now,
        idle_elapsed=now - self._last_activity,
        current_run_elapsed=0.0,
        total_waiting=total_waiting,
        charged_waiting=charged_waiting,
        effective_ceiling=ceiling,
        current_corr=working,
    )


def _report_working_children(
    self: IdleWatchdog, now: float, working: CorroborationSnapshot
) -> None:
    idle_elapsed = now - self._last_activity
    waiting_started_at = self._waiting_on_child_started_at
    if waiting_started_at is None:
        _enter_waiting_branch(self, now, idle_elapsed, working)
        waiting_started_at = now
    leave_reported_wait_uncharged(self, now)
    self._waiting_measured_at = now
    self._open_step_measured_at = None
    current_run_elapsed = now - waiting_started_at
    total_waiting = self._cumulative_waiting_on_child_seconds + current_run_elapsed
    effective_ceiling = self._effective_waiting_ceiling(working)
    _emit_progress_status(
        self,
        now=now,
        idle_elapsed=idle_elapsed,
        current_run_elapsed=current_run_elapsed,
        total_waiting=total_waiting,
        charged_waiting=total_waiting - self._progress_backed_waiting_seconds,
        effective_ceiling=effective_ceiling,
        current_corr=working,
    )
    _emit_subagent_progress(
        self,
        now=now,
        idle_elapsed=idle_elapsed,
        current_run_elapsed=current_run_elapsed,
        effective_ceiling=effective_ceiling,
        working_child_count=working.working_child_count,
    )


def handle_waiting_branch(
    self: IdleWatchdog,
    now: float,
    classify_quiet: Callable[[], AgentExecutionState],
) -> WatchdogVerdict:
    idle_elapsed = now - self._last_activity
    corroboration = self._safe_corroborate()
    _leave_answered_steps_uncharged(self, corroboration)
    waiting_started_at = self._waiting_on_child_started_at
    if waiting_started_at is None:
        _enter_waiting_branch(self, now, idle_elapsed, corroboration)
        waiting_started_at = now
    leave_reported_wait_uncharged(self, now)
    measure_open_step_wait(self, now, goes_on=corroboration.only_a_step_is_open)

    current_run_elapsed = now - waiting_started_at
    total_waiting = self._cumulative_waiting_on_child_seconds + current_run_elapsed

    current_quiet_state = _classify_quiet_state(self, classify_quiet)
    if current_quiet_state != AgentExecutionState.WAITING_ON_CHILD:
        return _handle_non_waiting_branch(self, now, idle_elapsed)

    current_corr = self._safe_corroborate()
    candidate_total = _waiting_charged_to_ceiling(self, total_waiting, current_corr)
    effective_ceiling = self._effective_waiting_ceiling(current_corr)
    effective_suspect, suspect_reason = self._compute_effective_suspect(
        current_corr.alive_by, candidate_total
    )

    stuck_verdict = _handle_stuck_job_ceiling(
        self,
        now=now,
        idle_elapsed=idle_elapsed,
        current_run_elapsed=current_run_elapsed,
        candidate_total=candidate_total,
        effective_ceiling=effective_ceiling,
        effective_suspect=effective_suspect,
        current_corr=current_corr,
    )
    if stuck_verdict is not None:
        return stuck_verdict

    ceiling_verdict = _handle_effective_ceiling(
        self,
        now=now,
        idle_elapsed=idle_elapsed,
        current_run_elapsed=current_run_elapsed,
        candidate_total=candidate_total,
        effective_ceiling=effective_ceiling,
        effective_suspect=effective_suspect,
        current_corr=current_corr,
    )
    if ceiling_verdict is not None:
        return ceiling_verdict

    _announce_suspicion(
        self,
        now=now,
        idle_elapsed=idle_elapsed,
        current_run_elapsed=current_run_elapsed,
        candidate_total=candidate_total,
        effective_ceiling=effective_ceiling,
        effective_suspect=effective_suspect,
        suspect_reason=suspect_reason,
        current_corr=current_corr,
    )
    _emit_progress_status(
        self,
        now=now,
        idle_elapsed=idle_elapsed,
        current_run_elapsed=current_run_elapsed,
        total_waiting=total_waiting,
        charged_waiting=candidate_total,
        effective_ceiling=effective_ceiling,
        current_corr=current_corr,
    )
    _emit_subagent_progress(
        self,
        now=now,
        idle_elapsed=idle_elapsed,
        current_run_elapsed=current_run_elapsed,
        effective_ceiling=effective_ceiling,
        working_child_count=current_corr.working_child_count,
    )

    return WatchdogVerdict.WAITING_ON_CHILD
