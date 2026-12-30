from __future__ import annotations

import json
import time
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast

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


class PiWorkerRuns:
    def __init__(
        self,
        registry: ChildLivenessRegistry,
        *,
        clock: Callable[[], float] = time.time,
        silence_limit_seconds: float = IDLE_TIMEOUT_SECONDS,
    ) -> None:
        self._registry = registry
        self._clock = clock
        self._silence_limit_seconds = silence_limit_seconds
        self._live_run_dirs: deque[Path] = deque(maxlen=64)
        self._refreshed_at: float | None = None
        self._last_progress_at: float | None = None

    def observe_line(self, line: str) -> None:
        run_dir = _launched_run_dir(line)
        if run_dir is not None and run_dir not in self._live_run_dirs:
            self._live_run_dirs.append(run_dir)
            self._refreshed_at = None

    def refresh(self) -> None:
        now = self._clock()
        if self._refreshed_at is not None and (
            0 <= now - self._refreshed_at < _REFRESH_INTERVAL_SECONDS
        ):
            return
        self._refreshed_at = now
        for run_dir in tuple(self._live_run_dirs):
            self._refresh_run(run_dir, now)

    def any_working(self) -> bool:
        self.refresh()
        return self._registry.snapshot("").active_count > 0

    def seconds_since_progress(self) -> float | None:
        if self._last_progress_at is None:
            return None
        return max(0.0, self._clock() - self._last_progress_at)

    def _refresh_run(self, run_dir: Path, now: float) -> None:
        child_id = str(run_dir)
        try:
            status = _object((run_dir / "status.json").read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            return
        state = status.get("state")
        if not isinstance(state, str):
            return
        if state not in _LIVE_STATES:
            self._live_run_dirs.remove(run_dir)
            self._registry.record_terminal_ack(child_id, terminal_state=state)
            return
        active_at = status.get("lastActivityAt", status.get("startedAt"))
        if not isinstance(active_at, int | float):
            return
        self._last_progress_at = max(self._last_progress_at or 0.0, active_at / _MILLISECONDS)
        if now - active_at / _MILLISECONDS >= self._silence_limit_seconds:
            return
        if not self._registry.has_child(child_id):
            pid = status.get("pid")
            self._registry.register_child(
                child_id, "", pid=pid if isinstance(pid, int) else None, phase="running"
            )
        self._registry.record_progress(child_id, phase="running")


__all__ = ["PiWorkerRuns"]
