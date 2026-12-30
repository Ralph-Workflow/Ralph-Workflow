from __future__ import annotations

import json
import time
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING, Final, NamedTuple, cast

from ralph.agents.execution_state.child_quiet_time import ChildQuietTime
from ralph.timeout_defaults import IDLE_TIMEOUT_SECONDS

if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.process.child_liveness import ChildLivenessRegistry

_LIVE_STATES: Final[frozenset[str]] = frozenset({"queued", "running"})
_LAUNCH_MARKER: Final[str] = '"asyncDir"'
_REFRESH_INTERVAL_SECONDS: Final[float] = 1.0
_MILLISECONDS: Final[float] = 1000.0


def _object(text: str) -> dict[str, object]:
    try:
        parsed = cast("object", json.loads(text))
    except json.JSONDecodeError:
        return {}
    return cast("dict[str, object]", parsed) if isinstance(parsed, dict) else {}


def _child(parent: dict[str, object], key: str) -> dict[str, object]:
    value = parent.get(key)
    return cast("dict[str, object]", value) if isinstance(value, dict) else {}


def _launched_run_dir(line: str) -> Path | None:
    if _LAUNCH_MARKER not in line:
        return None
    event = _object(line)
    if event.get("type") != "tool_execution_end":
        return None
    run_dir = _child(_child(event, "result"), "details").get("asyncDir")
    return Path(run_dir) if isinstance(run_dir, str) and run_dir else None


class _WorkerRun(NamedTuple):
    folder: Path
    quiet_time: ChildQuietTime


class PiWorkerRuns:
    def __init__(
        self,
        registry: ChildLivenessRegistry,
        *,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        silence_limit_seconds: float = IDLE_TIMEOUT_SECONDS,
    ) -> None:
        self._registry = registry
        self._clock = clock
        self._monotonic = monotonic
        self._silence_limit_seconds = silence_limit_seconds
        self._live_runs: deque[_WorkerRun] = deque(maxlen=64)
        self._refreshed_at: float | None = None
        self._last_progress_at: float | None = None
        self._last_active_at: float | None = None

    def observe_line(self, line: str) -> None:
        run_dir = _launched_run_dir(line)
        if run_dir is not None and all(run.folder != run_dir for run in self._live_runs):
            self._live_runs.append(_WorkerRun(run_dir, ChildQuietTime()))
            self._refreshed_at = None

    def refresh(self) -> None:
        now = self._clock()
        if self._refreshed_at is not None and (
            0 <= now - self._refreshed_at < _REFRESH_INTERVAL_SECONDS
        ):
            return
        self._refreshed_at = now
        for run in tuple(self._live_runs):
            self._refresh_run(run, now)

    def any_working(self) -> bool:
        self.refresh()
        return self._registry.snapshot("").active_count > 0

    def seconds_since_progress(self) -> float | None:
        if self._last_progress_at is None:
            return None
        return max(0.0, self._clock() - self._last_progress_at)

    def quiet_seconds(self) -> float | None:
        if self._last_active_at is None:
            return None
        return max(0.0, self._monotonic() - self._last_active_at)

    def _note_activity(self, quiet_time: ChildQuietTime, active_at: float, now: float) -> None:
        quiet_time.check((active_at,), wall_now=now, monotonic_now=self._monotonic())
        if quiet_time.active_at is not None:
            self._last_active_at = max(
                quiet_time.active_at, self._last_active_at or quiet_time.active_at
            )

    def _refresh_run(self, run: _WorkerRun, now: float) -> None:
        child_id = str(run.folder)
        try:
            status = _object((run.folder / "status.json").read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            return
        state = status.get("state")
        if not isinstance(state, str):
            return
        if state not in _LIVE_STATES:
            self._live_runs.remove(run)
            self._registry.record_terminal_ack(child_id, terminal_state=state)
            return
        active_at = status.get("lastActivityAt", status.get("startedAt"))
        if not isinstance(active_at, int | float):
            return
        self._last_progress_at = max(self._last_progress_at or 0.0, active_at / _MILLISECONDS)
        self._note_activity(run.quiet_time, active_at / _MILLISECONDS, now)
        if now - active_at / _MILLISECONDS >= self._silence_limit_seconds:
            return
        if not self._registry.has_child(child_id):
            pid = status.get("pid")
            self._registry.register_child(
                child_id, "", pid=pid if isinstance(pid, int) else None, phase="running"
            )
        self._registry.record_progress(child_id, phase="running")


__all__ = ["PiWorkerRuns"]
