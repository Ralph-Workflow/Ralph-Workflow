from __future__ import annotations

from typing import TYPE_CHECKING

from ralph.agents.idle_watchdog._stop_limit import shows_work
from ralph.agents.idle_watchdog.waiting_status_kind import WaitingStatusKind
from ralph.agents.idle_watchdog.watchdog_fire_reason import WatchdogFireReason
from ralph.display._waiting_words import IS_STOPPED, MAY_BE_STUCK, STOP_NEAR
from ralph.process.child_liveness import AliveBy

if TYPE_CHECKING:
    from ralph.agents.idle_watchdog.waiting_status_event import WaitingStatusEvent

_EARLY_GAP_SECONDS = 120.0
_LATE_GAP_SECONDS = 300.0
_LATE_AFTER_SECONDS = 600.0
_STOP_NEAR_GAP_SECONDS = 60.0
_STOP_NEAR_SECONDS = 300.0
_STOP_NEAR_SHARE = 0.25
_SECONDS_ONLY_BELOW = 120.0
_REPORT_OVERDUE_AFTER_INTERVALS = 1.5

_NOTHING_SHOWS_WORK = "nothing shows that it is still working"
_STEP_IS_OPEN = "the model or a tool call has not finished"
_EVIDENCE: dict[object, str] = {
    AliveBy.FRESH_PROGRESS: "its background work is making progress",
    AliveBy.OS_DESCENDANT_BUSY: "a process it started is using the CPU",
    AliveBy.CHILD_TASK_ALIVE: "a subagent is waiting for its own command",
    AliveBy.FRESH_HEARTBEAT_ONLY: "the work is alive but shows no new work",
    AliveBy.OS_DESCENDANT_ONLY_STALE_PROGRESS: "a process it started is alive but shows no work",
    AliveBy.CPU_IDLE_WHILE_ALIVE: "the work is alive but uses no CPU",
    AliveBy.LOG_STALE_WHILE_ALIVE: "the work is alive but writes nothing to its log",
}
_KEEPS_FULL_LIMIT = frozenset(
    {AliveBy.FRESH_PROGRESS, AliveBy.OS_DESCENDANT_BUSY, AliveBy.CHILD_TASK_ALIVE, None}
)
_WAIT_RULE = WatchdogFireReason.CHILDREN_PERSIST_TOO_LONG.value
_SESSION_RULE = WatchdogFireReason.SESSION_CEILING_EXCEEDED.value
_OPERATOR_RULE = WatchdogFireReason.OPERATOR_CAP_REACHED.value
_SILENCE_RULE = WatchdogFireReason.CONFLICT_INACTIVITY.value
_STUCK_RULE = WatchdogFireReason.STRICTLY_STUCK.value
_RULES_THAT_ACTIVITY_CANNOT_STOP = frozenset({_SESSION_RULE, _OPERATOR_RULE})
_ACTIVITY_ONLY_RULES = frozenset({_OPERATOR_RULE, _SILENCE_RULE})
_KINDS_WITH_EVIDENCE = frozenset(
    {
        WaitingStatusKind.ENTERED,
        WaitingStatusKind.PROGRESS,
        WaitingStatusKind.SUSPECTED_FROZEN,
        WaitingStatusKind.HARD_STOP,
    }
)
_COUNTED: dict[str, str] = {
    _SESSION_RULE: " of its run time",
    _OPERATOR_RULE: " of its run time",
    _SILENCE_RULE: " without activity",
    _STUCK_RULE: " without a sign of work",
}
_LIMIT_FOR: dict[str, str] = {
    _WAIT_RULE: "for waiting",
    _SESSION_RULE: "for its run time",
    _OPERATOR_RULE: "for its run time",
    _SILENCE_RULE: "without activity",
    _STUCK_RULE: "without a sign of work",
}


class WaitingReport:
    def __init__(self) -> None:
        self._waiting = False
        self._stopped = False
        self._paused = False
        self._waiting_since = 0.0
        self._works = False
        self._work: str | None = None
        self._quiet_since = 0.0
        self._active_until = 0.0
        self._stall_told = False
        self._told_at = 0.0
        self._told_evidence: str | None = None
        self._told_limit: tuple[str, float] | None = None
        self._told_near = False

    def line_for(self, event: WaitingStatusEvent, agent_name: str | None) -> str | None:
        agent = agent_name or "The agent"
        line: str | None = None
        match event.kind:
            case WaitingStatusKind.ENTERED if self._paused:
                self._waiting = True
                self._paused = False
            case WaitingStatusKind.ENTERED:
                self._waiting = True
                self._stopped = False
                self._remember(event, evidence=None)
                line = _started_line(event, agent)
            case WaitingStatusKind.PROGRESS:
                line = self._progress_line(event, agent)
            case WaitingStatusKind.SUSPECTED_FROZEN if _works(event):
                line = self._progress_line(event, agent)
            case WaitingStatusKind.SUSPECTED_FROZEN:
                line = (
                    f"{_stop_near_prefix(event, agent)}{agent} {MAY_BE_STUCK}: "
                    f"it {_so_far(event)}{self._limit_change(event)}"
                )
                self._remember(event, evidence=_evidence(event))
            case WaitingStatusKind.HARD_STOP:
                self._waiting = False
                self._stopped = True
                line = f"{agent} {IS_STOPPED}: {_stop_reason(event)}"
            case WaitingStatusKind.EXITED if event.may_resume:
                self._waiting = False
                self._paused = True
            case WaitingStatusKind.EXITED if not self._stopped:
                self._waiting = False
                self._paused = False
                waited = _duration(max(_waited(event), event.idle_elapsed_seconds))
                line = f"{agent} is no longer waiting (it waited {waited})"
            case WaitingStatusKind.STALLED if not self._waiting:
                self._stall_told = True
                quiet = _duration(event.idle_elapsed_seconds)
                line = f"{agent} looks stalled: no activity for {quiet}"
            case WaitingStatusKind.STALL_RESUMED if self._stall_told:
                self._stall_told = False
                line = f"{agent} is active again"
            case _:
                pass
        return line

    def is_done_after(self, event: WaitingStatusEvent) -> bool:
        return not (self._waiting or self._paused) and event.kind in {
            WaitingStatusKind.EXITED,
            WaitingStatusKind.STALL_RESUMED,
        }

    @property
    def stopped(self) -> bool:
        return self._stopped

    def status_detail(self, now: float) -> str | None:
        if self._work is None:
            return None
        waited = _duration(now - self._waiting_since)
        if now < self._active_until:
            return f"{self._work}, active, {waited} so far"
        quiet = _duration(now - self._quiet_since)
        so_far = "" if quiet == waited else f", {waited} so far"
        return f"{self._work}, quiet {quiet}{so_far}"

    def attention(self, event: WaitingStatusEvent, now: float) -> str | None:
        if event.kind in _KINDS_WITH_EVIDENCE:
            self._works = _works(event)
            self._work = _work_in_brief(event)
            self._waiting_since = now - _waited(event)
            quiet = _quiet_seconds(event)
            interval = event.report_interval_seconds
            self._quiet_since = now - quiet
            self._active_until = (
                now + _REPORT_OVERDUE_AFTER_INTERVALS * interval
                if self._works and quiet < interval
                else 0.0
            )
        if event.kind in {WaitingStatusKind.EXITED, WaitingStatusKind.HARD_STOP}:
            self._work = None
            return None
        if event.stall_active and not (self._works and self._waiting):
            return "stalled"
        return "waiting" if self._waiting else None

    def _progress_line(self, event: WaitingStatusEvent, agent: str) -> str | None:
        evidence = _evidence(event)
        near = _stop_is_near(event)
        changed = (
            near is not self._told_near
            or _limit(event) != self._told_limit
            or (self._told_evidence is not None and evidence != self._told_evidence)
        )
        waited = _waited(event)
        restarted = waited < self._told_at
        if not (changed or restarted) and waited - self._told_at < self._gap(near=near):
            self._told_evidence = evidence
            return None
        line = f"{_stop_near_prefix(event, agent)}{agent} {_so_far(event)}"
        line += self._limit_change(event)
        self._remember(event, evidence=evidence)
        return line

    def _limit_change(self, event: WaitingStatusEvent) -> str:
        rule, limit = _limit(event)
        if self._told_limit is None or self._told_limit == (rule, limit):
            return ""
        told_rule, told_limit = self._told_limit
        if rule == told_rule:
            return f", so the limit is now {_duration(limit)} instead of {_duration(told_limit)}"
        return f"; now the {_duration(limit)} limit {_LIMIT_FOR.get(rule, '')} ends first"

    def _gap(self, *, near: bool) -> float:
        if near:
            return _STOP_NEAR_GAP_SECONDS
        return _EARLY_GAP_SECONDS if self._told_at < _LATE_AFTER_SECONDS else _LATE_GAP_SECONDS

    def _remember(self, event: WaitingStatusEvent, *, evidence: str | None) -> None:
        self._told_at = _waited(event)
        self._told_evidence = evidence
        self._told_limit = _limit(event)
        self._told_near = _stop_is_near(event)


def _waited(event: WaitingStatusEvent) -> float:
    waited = event.waited_seconds
    return event.current_run_seconds if waited is None else waited


def _so_far(event: WaitingStatusEvent) -> str:
    if _limit(event)[0] in _ACTIVITY_ONLY_RULES:
        ran = _duration(event.current_run_seconds)
        quiet = _duration(event.idle_elapsed_seconds)
        return f"has been working for {ran}, last activity {quiet} ago{_allowance(event)}"
    if _only_a_step_is_open(event):
        return f"is still waiting for the model or a tool call to finish, {_last_activity(event)}"
    return f"is still waiting for its background work, {_last_activity(event)}: {_evidence(event)}"


def _started_line(event: WaitingStatusEvent, agent: str) -> str:
    awaited = (
        "the model or a tool call to finish"
        if _only_a_step_is_open(event)
        else "its background work"
    )
    line = f"{agent} is waiting for {awaited}, {_last_activity(event)}"
    return f"{_stop_near_prefix(event, agent)}{line}"


def _last_activity(event: WaitingStatusEvent) -> str:
    return f"last activity {_duration(_quiet_seconds(event))} ago{_allowance(event)}"


def _quiet_seconds(event: WaitingStatusEvent) -> float:
    quiet = event.seconds_since_any_activity
    return event.idle_elapsed_seconds if quiet is None else quiet


def _stop_near_prefix(event: WaitingStatusEvent, agent: str) -> str:
    if not _stop_is_near(event):
        return ""
    rule, limit = _limit(event)
    left = _duration(max(limit - _used(event), 0.0), nearest=True)
    escape = "" if rule in _RULES_THAT_ACTIVITY_CANNOT_STOP else " unless it continues"
    return f"{STOP_NEAR}: Ralph stops {agent} in about {left}{escape}. "


def _stop_is_near(event: WaitingStatusEvent) -> bool:
    _, limit = _limit(event)
    return limit - _used(event) <= min(_STOP_NEAR_SECONDS, limit * _STOP_NEAR_SHARE)


def _stop_reason(event: WaitingStatusEvent) -> str:
    rule, limit = _limit(event)
    allowed = _duration(limit)
    evidence = _evidence(event)
    match rule:
        case WatchdogFireReason.SESSION_CEILING_EXCEEDED:
            return f"one agent run is limited to {allowed}"
        case WatchdogFireReason.NO_OUTPUT_AT_START:
            return f"it had {allowed} for its first output and produced none"
        case WatchdogFireReason.NO_PROGRESS_QUIET:
            return f"a run that shows no progress is limited to {allowed} ({evidence})"
        case WatchdogFireReason.STRICTLY_STUCK:
            return f"waiting without a sign of work is limited to {allowed} ({evidence})"
        case _:
            full = event.diagnostic.get("alive_by") in _KEEPS_FULL_LIMIT
            when = "" if full else f" when {evidence}"
            used = f"{_duration(_used(event))} are used"
            if _only_a_step_is_open(event):
                return f"waiting for the model or a tool call is limited to {allowed}, and {used}"
            return f"waiting for background work is limited to {allowed}{when}, and {used}"


def _allowance(event: WaitingStatusEvent) -> str:
    rule, limit = _limit(event)
    counted = _COUNTED.get(rule, "")
    if limit < _SECONDS_ONLY_BELOW:
        return f" ({_used(event):.0f} of {limit:.0f} s{counted} used)"
    return f" ({_used(event) // 60:.0f} of {limit / 60:.0f} min{counted} used)"


def _works(event: WaitingStatusEvent) -> bool:
    return shows_work(event.diagnostic.get("alive_by"), event.diagnostic.get("working_child_count"))


def _only_a_step_is_open(event: WaitingStatusEvent) -> bool:
    return event.diagnostic.get("only_a_step_is_open") is True and not _works(event)


def _evidence(event: WaitingStatusEvent) -> str:
    if _only_a_step_is_open(event):
        return _STEP_IS_OPEN
    alive_by = event.diagnostic.get("alive_by")
    working = event.diagnostic.get("working_child_count")
    counts_workers = _works(event) and alive_by != AliveBy.CHILD_TASK_ALIVE
    if counts_workers and isinstance(working, int) and working > 0:
        return "1 subagent is working" if working == 1 else f"{working} subagents are working"
    return _EVIDENCE.get(alive_by, _NOTHING_SHOWS_WORK)


def _work_in_brief(event: WaitingStatusEvent) -> str:
    if _only_a_step_is_open(event):
        return "model or tool call open"
    if not _works(event):
        return "no sign of work"
    if event.diagnostic.get("alive_by") == AliveBy.CHILD_TASK_ALIVE:
        return "subagent's command"
    working = event.diagnostic.get("working_child_count")
    only_a_process = event.diagnostic.get("alive_by") == AliveBy.OS_DESCENDANT_BUSY and not working
    return "busy process" if only_a_process else "subagents"


def _used(event: WaitingStatusEvent) -> float:
    used = event.diagnostic.get("stop_used_seconds")
    return float(used) if isinstance(used, (int, float)) else event.cumulative_seconds


def _limit(event: WaitingStatusEvent) -> tuple[str, float]:
    rule = event.diagnostic.get("stop_rule")
    limit = event.diagnostic.get("stop_limit_seconds")
    return (
        rule if isinstance(rule, str) else _WAIT_RULE,
        float(limit) if isinstance(limit, (int, float)) else event.ceiling_seconds,
    )


def _duration(seconds: float, *, nearest: bool = False) -> str:
    if seconds < _SECONDS_ONLY_BELOW:
        return f"{seconds:.0f} s"
    minutes = round(seconds / 60) if nearest else int(seconds // 60)
    return f"{minutes} min"
