from __future__ import annotations

import re
import time
from collections import deque
from typing import TYPE_CHECKING, Final

from ralph.agents.execution_state.child_quiet_time import ChildQuietTime

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path

    from ralph.process.child_liveness import ChildLivenessRegistry

_THREAD_ID: Final[re.Pattern[str]] = re.compile(r"[0-9A-Za-z-]{8,64}")
_REFRESH_INTERVAL_SECONDS: Final[float] = 1.0


class _SessionFile:
    __slots__ = ("path", "quiet_time", "thread_id")

    def __init__(self, thread_id: str) -> None:
        self.thread_id = thread_id
        self.path: Path | None = None
        self.quiet_time = ChildQuietTime()


class CodexSessionFiles:
    def __init__(
        self,
        home: Path,
        registry: ChildLivenessRegistry | None = None,
        *,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._registry = registry
        self._clock = clock
        self._monotonic = monotonic
        self._sessions = home / "sessions"
        self._files: deque[_SessionFile] = deque(maxlen=64)
        self._refreshed_at: float | None = None

    def refresh(self, thread_ids: Iterable[str]) -> None:
        now = self._monotonic()
        if self._refreshed_at is not None and now - self._refreshed_at < _REFRESH_INTERVAL_SECONDS:
            return
        self._refreshed_at = now
        named = tuple(thread_ids)
        for ended in [file for file in self._files if file.thread_id not in named]:
            self._files.remove(ended)
            if self._registry is not None:
                self._registry.record_terminal_ack(ended.thread_id)
        known = {file.thread_id for file in self._files}
        self._files.extend(_SessionFile(name) for name in named if name not in known)
        for file in self._files:
            self._check(file, now)

    def seconds_since_progress(self) -> float | None:
        written_at = [at for file in self._files if (at := file.quiet_time.active_at) is not None]
        return max(0.0, self._monotonic() - max(written_at)) if written_at else None

    def _check(self, file: _SessionFile, now: float) -> None:
        try:
            if file.path is None:
                file.path = _find(self._sessions, file.thread_id)
            if file.path is None:
                return
            written_at = file.path.stat().st_mtime
        except OSError:
            file.path = None
            return
        before = file.quiet_time.active_at
        file.quiet_time.check((written_at,), wall_now=self._clock(), monotonic_now=now)
        if file.quiet_time.active_at != before:
            self._record_progress(file.thread_id)

    def _record_progress(self, thread_id: str) -> None:
        if self._registry is None:
            return
        if not self._registry.has_child(thread_id):
            self._registry.register_child(thread_id, "", phase="running")
        self._registry.record_progress(thread_id, phase="running")


def _find(sessions: Path, thread_id: str) -> Path | None:
    if _THREAD_ID.fullmatch(thread_id) is None:
        return None
    return next(sessions.glob(f"*/*/*/rollout-*-{thread_id}.jsonl"), None)


__all__ = ["CodexSessionFiles"]
