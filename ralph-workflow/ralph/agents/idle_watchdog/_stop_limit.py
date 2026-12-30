from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ralph.agents.idle_watchdog.watchdog_fire_reason import WatchdogFireReason
from ralph.process.child_liveness import AliveBy

if TYPE_CHECKING:
    from ralph.agents.idle_watchdog.corroboration_snapshot import CorroborationSnapshot
    from ralph.agents.idle_watchdog.idle_watchdog import IdleWatchdog


_WORK_SIGNS = frozenset(
    {AliveBy.FRESH_PROGRESS, AliveBy.OS_DESCENDANT_BUSY, AliveBy.CHILD_TASK_ALIVE}
)


@dataclass(frozen=True)
class StopLimit:
    rule: WatchdogFireReason
    used_seconds: float
    limit_seconds: float

    def diagnostic(self) -> dict[str, str | int | float | bool]:
        return {
            "stop_rule": self.rule.value,
            "stop_used_seconds": round(self.used_seconds, 1),
            "stop_limit_seconds": self.limit_seconds,
        }


def _left_seconds(limit: StopLimit) -> float:
    return limit.limit_seconds - limit.used_seconds


def first_waiting_limit(
    self: IdleWatchdog,
    *,
    now: float,
    charged_seconds: float,
    effective_ceiling: float,
    corroboration: CorroborationSnapshot,
) -> StopLimit:
    session = session_limit(self, now)
    if session is not None and corroboration.alive_by == AliveBy.FRESH_PROGRESS:
        return session
    stuck_ceiling = self._config.stuck_job_sub_ceiling_seconds
    ceiling = (
        min(effective_ceiling, stuck_ceiling)
        if stuck_ceiling is not None and stuck_job_ceiling_applies(self, corroboration)
        else effective_ceiling
    )
    limits = [StopLimit(WatchdogFireReason.CHILDREN_PERSIST_TOO_LONG, charged_seconds, ceiling)]
    if session is not None:
        limits.append(session)
    stuck_since = self._strictly_stuck_run_started_at
    strictly_stuck_ceiling = self._config.no_progress_quiet_strictly_stuck_seconds
    if stuck_since is not None and strictly_stuck_ceiling is not None:
        limits.append(
            StopLimit(WatchdogFireReason.STRICTLY_STUCK, now - stuck_since, strictly_stuck_ceiling)
        )
    return min(limits, key=_left_seconds)


def first_activity_only_limit(
    self: IdleWatchdog, *, idle_timeout: float, last_age: float, invocation_elapsed: float
) -> StopLimit:
    idle = StopLimit(WatchdogFireReason.CONFLICT_INACTIVITY, last_age, idle_timeout)
    cap = self._config.activity_only_operator_cap_seconds
    if cap is None:
        return idle
    operator = StopLimit(WatchdogFireReason.OPERATOR_CAP_REACHED, invocation_elapsed, cap)
    return min(idle, operator, key=_left_seconds)


def session_limit(self: IdleWatchdog, now: float) -> StopLimit | None:
    ceiling = self._config.max_session_seconds
    if ceiling is None:
        return None
    return StopLimit(
        WatchdogFireReason.SESSION_CEILING_EXCEEDED, now - self._session_started_at, ceiling
    )


def stuck_job_ceiling_applies(self: IdleWatchdog, corroboration: CorroborationSnapshot) -> bool:
    return bool(
        corroboration.scoped_child_active and corroboration.alive_by in self._STUCK_ALIVE_BY_VALUES
    )


def shows_work(alive_by: object, working_child_count: object) -> bool:
    return alive_by in _WORK_SIGNS or (
        alive_by is None and isinstance(working_child_count, int) and working_child_count > 0
    )
