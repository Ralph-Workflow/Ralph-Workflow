from __future__ import annotations

import contextlib
import json
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast
from urllib.parse import unquote, urlsplit

from ralph.timeout_defaults import IDLE_TIMEOUT_SECONDS

if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.process.child_liveness import ChildLivenessRegistry

_DISPATCH_MARKER: Final[str] = '"log_uri"'
_TAIL_BYTES: Final[int] = 65536


def _object(text: str | bytes) -> dict[str, object]:
    try:
        parsed = cast("object", json.loads(text))
    except ValueError:
        return {}
    return cast("dict[str, object]", parsed) if isinstance(parsed, dict) else {}


def _child(parent: dict[str, object], key: str) -> dict[str, object]:
    value = parent.get(key)
    return cast("dict[str, object]", value) if isinstance(value, dict) else {}


def _dispatched_transcripts(line: str) -> list[Path]:
    if _DISPATCH_MARKER not in line:
        return []
    step = _child(_object(line), "step_update")
    if step.get("step_type") != "subagent":
        return []
    subagents = _child(step, "subagent_info").get("subagents")
    if not isinstance(subagents, list):
        return []
    lead = step.get("conversation_id")
    transcripts: list[Path] = []
    for subagent in cast("list[object]", subagents):
        if not isinstance(subagent, dict):
            continue
        child = cast("dict[str, object]", subagent)
        if lead is not None and child.get("conversation_id") == lead:
            continue
        log_uri = child.get("log_uri")
        if isinstance(log_uri, str) and log_uri.startswith("file://"):
            transcripts.append(Path(unquote(urlsplit(log_uri).path)))
    return transcripts


def _size(transcript: Path) -> int:
    try:
        return transcript.stat().st_size
    except OSError:
        return 0


def _gave_its_final_answer(transcript: Path, size: int) -> bool:
    with transcript.open("rb") as stream:
        stream.seek(max(0, size - _TAIL_BYTES))
        lines = stream.read(_TAIL_BYTES).splitlines()
    last = _object(lines[-1]) if lines else {}
    return (
        last.get("type") == "PLANNER_RESPONSE"
        and last.get("status") == "DONE"
        and not last.get("tool_calls")
    )


@dataclass
class _Transcript:
    path: Path
    known_size: int


class AgyWorkerRuns:
    def __init__(
        self,
        registry: ChildLivenessRegistry | None = None,
        *,
        clock: Callable[[], float] = time.time,
        silence_limit_seconds: float = IDLE_TIMEOUT_SECONDS,
    ) -> None:
        self._registry = registry
        self._clock = clock
        self._silence_limit_seconds = silence_limit_seconds
        self._transcripts: deque[_Transcript] = deque(maxlen=64)

    def observe_line(self, line: str) -> None:
        for path in _dispatched_transcripts(line):
            if all(transcript.path != path for transcript in self._transcripts):
                self._transcripts.append(_Transcript(path, _size(path)))

    def refresh(self) -> None:
        if self._registry is None:
            return
        for transcript in self._transcripts:
            size = _size(transcript.path)
            has_new_entries = size > transcript.known_size
            transcript.known_size = size
            if has_new_entries:
                self._record_new_entries(self._registry, transcript.path, size)

    def _record_new_entries(
        self, registry: ChildLivenessRegistry, transcript: Path, size: int
    ) -> None:
        child_id = str(transcript)
        try:
            ended = _gave_its_final_answer(transcript, size)
        except OSError:
            return
        if ended:
            registry.record_terminal_ack(child_id)
            return
        if not registry.has_child(child_id):
            registry.register_child(child_id, "", phase="running")
        registry.record_progress(child_id, phase="running")

    def any_working(self) -> bool:
        return any(self._is_working(transcript.path) for transcript in self._transcripts)

    def working_count(self) -> int:
        return sum(self._is_working(transcript.path) for transcript in self._transcripts)

    def seconds_since_progress(self) -> float | None:
        written_at: list[float] = []
        for transcript in self._transcripts:
            with contextlib.suppress(OSError):
                written_at.append(transcript.path.stat().st_mtime)
        return max(0.0, self._clock() - max(written_at)) if written_at else None

    def _is_working(self, transcript: Path) -> bool:
        try:
            status = transcript.stat()
            if self._clock() - status.st_mtime >= self._silence_limit_seconds:
                return False
            return not _gave_its_final_answer(transcript, status.st_size)
        except OSError:
            return False


__all__ = ["AgyWorkerRuns"]
