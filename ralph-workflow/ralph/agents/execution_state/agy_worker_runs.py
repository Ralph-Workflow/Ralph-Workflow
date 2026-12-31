from __future__ import annotations

import contextlib
import json
import re
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast
from urllib.parse import unquote, urlsplit

import psutil

from ralph.agents.execution_state.child_quiet_time import ChildQuietTime
from ralph.timeout_defaults import IDLE_TIMEOUT_SECONDS

if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.process.child_liveness import ChildLivenessRegistry

_DISPATCH_MARKER: Final[str] = '"log_uri"'
_CONVERSATION_VARIABLE: Final[str] = "ANTIGRAVITY_CONVERSATION_ID"
_TASK_STARTED: Final[re.Pattern[str]] = re.compile(
    r"^Tool is running as a background task with task id: \S+/(task-\d+)$"
    r"(?:\nTask Description: (.*))?",
    re.MULTILINE,
)
_TASK_ENDED: Final[re.Pattern[str]] = re.compile(
    r'\bTask (?:id )?"[^"\s]+/(task-\d+)" (?:finished|(?:was )?cancell?ed)\b'
)
_TASK_MESSAGE: Final[re.Pattern[str]] = re.compile(
    r"^\[Message\] timestamp=\S+ sender=\S+/(task-\d+) ", re.MULTILINE
)
_TIMER: Final[re.Pattern[str]] = re.compile(r"Timer: ((?:[\d.]+(?:h|ms|m|s))+), Prompt: ")
_REPEATING_TIMER: Final[str] = "Cron: "
_DURATION_PART: Final[re.Pattern[str]] = re.compile(r"([\d.]+)(h|ms|m|s)")
_SECONDS_PER_UNIT: Final[dict[str, float]] = {"h": 3600.0, "m": 60.0, "s": 1.0, "ms": 0.001}


def _object(text: str | bytes) -> dict[str, object]:
    try:
        parsed = cast("object", json.loads(text))
    except ValueError:
        return {}
    return cast("dict[str, object]", parsed) if isinstance(parsed, dict) else {}


def _child(parent: dict[str, object], key: str) -> dict[str, object]:
    value = parent.get(key)
    return cast("dict[str, object]", value) if isinstance(value, dict) else {}


def _dispatched_transcripts(line: str) -> list[tuple[Path, object]]:
    if _DISPATCH_MARKER not in line:
        return []
    step = _child(_object(line), "step_update")
    if step.get("step_type") != "subagent":
        return []
    subagents = _child(step, "subagent_info").get("subagents")
    if not isinstance(subagents, list):
        return []
    lead = step.get("conversation_id")
    transcripts: list[tuple[Path, object]] = []
    for subagent in cast("list[object]", subagents):
        if not isinstance(subagent, dict):
            continue
        child = cast("dict[str, object]", subagent)
        conversation = child.get("conversation_id")
        if lead is not None and conversation == lead:
            continue
        log_uri = child.get("log_uri")
        if isinstance(log_uri, str) and log_uri.startswith("file://"):
            transcripts.append((Path(unquote(urlsplit(log_uri).path)), conversation))
    return transcripts


def _conversation_of(pid: int) -> str | None:
    try:
        return psutil.Process(pid).environ().get(_CONVERSATION_VARIABLE)
    except (psutil.Error, OSError):
        return None


def _size(transcript: Path) -> int:
    try:
        return transcript.stat().st_size
    except OSError:
        return 0


def _is_an_answer(entry: dict[str, object]) -> bool:
    return (
        entry.get("type") == "PLANNER_RESPONSE"
        and entry.get("status") == "DONE"
        and not entry.get("tool_calls")
    )


def _written_at(entry: dict[str, object]) -> float | None:
    try:
        return datetime.fromisoformat(str(entry.get("created_at"))).timestamp()
    except ValueError:
        return None


def _timer_seconds(duration: str) -> float:
    return sum(
        float(part.expand(r"\1")) * _SECONDS_PER_UNIT[part.expand(r"\2")]
        for part in _DURATION_PART.finditer(duration)
    )


class _Transcript:
    __slots__ = (
        "_answered",
        "_read_bytes",
        "_schedules",
        "busy_at",
        "conversation",
        "has_live_process",
        "known_size",
        "path",
        "quiet_time",
        "running_commands",
    )

    def __init__(self, path: Path, conversation: object) -> None:
        self.path = path
        self.conversation = conversation
        self.busy_at: float | None = None
        self.has_live_process = False
        self.quiet_time = ChildQuietTime()
        self.running_commands: tuple[str, ...] = ()
        self._schedules: deque[tuple[str, float | None]] = deque(maxlen=64)
        self._answered = False
        self._read_bytes = 0
        self.known_size = self.written_size()

    def written_size(self) -> int:
        return sum(_size(path) for path in self._written_files())

    def last_active_at(self) -> float | None:
        return max(self.activity_times(), default=None)

    def activity_times(self) -> tuple[float, ...]:
        active_at = [] if self.busy_at is None else [self.busy_at]
        for path in self._written_files():
            with contextlib.suppress(OSError):
                active_at.append(path.stat().st_mtime)
        return tuple(active_at)

    def has_ended(self, now: float) -> bool:
        self._read_new_entries()
        return self._answered and not self.has_open_task(now)

    def has_open_task(self, now: float) -> bool:
        return bool(self.running_commands) or any(
            due_at is None or now < due_at for _, due_at in self._schedules
        )

    def works_through_processes(self) -> bool:
        return not self._answered or bool(self.running_commands)

    def _written_files(self) -> tuple[Path, ...]:
        logs = self.path.parent.parent / "tasks"
        return (self.path, *(logs / f"{name}.log" for name in self.running_commands))

    def _read_new_entries(self) -> None:
        if _size(self.path) <= self._read_bytes:
            return
        with self.path.open("rb") as stream:
            stream.seek(self._read_bytes)
            new = stream.read()
        *complete, unfinished = new.split(b"\n")
        self._read_bytes += len(new) - len(unfinished)
        for line in complete:
            self._note_tasks(_object(line))
        last = next((line for line in (unfinished, *reversed(complete)) if line.strip()), None)
        if last is not None:
            self._answered = _is_an_answer(_object(last))

    def _note_tasks(self, entry: dict[str, object]) -> None:
        content = str(entry.get("content", ""))
        if entry.get("status") == "RUNNING":
            for started in _TASK_STARTED.finditer(content):
                self._open_task(started.expand(r"\1"), started.expand(r"\2"), _written_at(entry))
        for ended in _TASK_ENDED.finditer(content):
            self._close_task(ended.expand(r"\1"))
        if entry.get("type") == "SYSTEM_MESSAGE":
            for message in _TASK_MESSAGE.finditer(content):
                name = message.expand(r"\1")
                if any(name == timer and due_at is not None for timer, due_at in self._schedules):
                    self._close_task(name)

    def _open_task(self, name: str, description: str, started_at: float | None) -> None:
        timer = _TIMER.match(description)
        if timer is not None and started_at is not None:
            due_at = started_at + _timer_seconds(timer.expand(r"\1"))
            self._schedules.append((name, due_at))
        elif description.startswith(_REPEATING_TIMER):
            self._schedules.append((name, None))
        elif name not in self.running_commands:
            self.running_commands = (*self.running_commands, name)

    def _close_task(self, name: str) -> None:
        for schedule in [entry for entry in self._schedules if entry[0] == name]:
            self._schedules.remove(schedule)
        self.running_commands = tuple(n for n in self.running_commands if n != name)


class AgyWorkerRuns:
    def __init__(
        self,
        registry: ChildLivenessRegistry | None = None,
        *,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        silence_limit_seconds: float = IDLE_TIMEOUT_SECONDS,
        conversation_of: Callable[[int], str | None] = _conversation_of,
    ) -> None:
        self._conversation_of = conversation_of
        self._registry = registry
        self._clock = clock
        self._monotonic = monotonic
        self._silence_limit_seconds = silence_limit_seconds
        self._transcripts: deque[_Transcript] = deque(maxlen=64)
        self.lead_call_is_open = False

    def observe_line(self, line: str) -> None:
        step = _child(_object(line), "step_update")
        if step:
            self.lead_call_is_open = (
                step.get("step_type") == "tool" and step.get("state") == "ACTIVE"
            )
        for path, conversation in _dispatched_transcripts(line):
            if all(transcript.path != path for transcript in self._transcripts):
                transcript = _Transcript(path, conversation)
                self._check_quiet_time(transcript)
                self._transcripts.append(transcript)

    def observe_processes(self, *, live: frozenset[int], busy: frozenset[int]) -> None:
        now = self._clock()
        unfinished = [t for t in self._transcripts if self._is_unfinished(t, now)]
        for transcript in self._transcripts:
            transcript.has_live_process = False
        if not unfinished:
            return
        owners = {pid: self._conversation_of(pid) for pid in live | busy}
        busy_owners = {owners[pid] for pid in busy}
        for transcript in unfinished:
            if transcript.conversation not in owners.values():
                continue
            transcript.has_live_process = transcript.has_open_task(now)
            if transcript.conversation in busy_owners and transcript.works_through_processes():
                transcript.busy_at = now
                if self._registry is not None:
                    self._record_progress(self._registry, str(transcript.path), ended=False)

    def any_task_has_a_live_process(self) -> bool:
        return any(transcript.has_live_process for transcript in self._transcripts)

    def refresh(self) -> None:
        if self._registry is None:
            return
        for transcript in self._transcripts:
            with contextlib.suppress(OSError):
                ended = transcript.has_ended(self._clock())
                size = transcript.written_size()
                if size != transcript.known_size:
                    transcript.known_size = size
                    self._record_progress(self._registry, str(transcript.path), ended=ended)

    def _record_progress(
        self, registry: ChildLivenessRegistry, child_id: str, *, ended: bool
    ) -> None:
        if ended:
            registry.record_terminal_ack(child_id)
            return
        if not registry.has_child(child_id):
            registry.register_child(child_id, "", phase="running")
        registry.record_progress(child_id, phase="running")

    def any_working(self) -> bool:
        return any(self._is_working(transcript) for transcript in self._transcripts)

    def working_count(self) -> int:
        return sum(
            transcript.has_live_process or self._is_working(transcript)
            for transcript in self._transcripts
        )

    def seconds_since_progress(self) -> float | None:
        active_at = [
            at
            for transcript in self._transcripts
            if (at := transcript.last_active_at()) is not None
        ]
        return max(0.0, self._clock() - max(active_at)) if active_at else None

    def quiet_seconds(self) -> float | None:
        for transcript in self._transcripts:
            self._check_quiet_time(transcript)
        active_at = [
            at
            for transcript in self._transcripts
            if (at := transcript.quiet_time.active_at) is not None
        ]
        return max(0.0, self._monotonic() - max(active_at)) if active_at else None

    def _check_quiet_time(self, transcript: _Transcript) -> None:
        transcript.quiet_time.check(
            transcript.activity_times(),
            wall_now=self._clock(),
            monotonic_now=self._monotonic(),
        )

    def _is_working(self, transcript: _Transcript) -> bool:
        now = self._clock()
        active_at = transcript.last_active_at()
        return (
            self._is_unfinished(transcript, now)
            and active_at is not None
            and now - active_at < self._silence_limit_seconds
        )

    def _is_unfinished(self, transcript: _Transcript, now: float) -> bool:
        try:
            return not transcript.has_ended(now)
        except OSError:
            return False


__all__ = ["AgyWorkerRuns"]
