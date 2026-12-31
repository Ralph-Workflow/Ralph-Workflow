from __future__ import annotations

from collections import deque
from typing import TYPE_CHECKING, NamedTuple, Protocol, runtime_checkable

from psutil import Error as PsutilError

from ralph.process.manager._liveness_assessor import LivenessConfig, LivenessWindow

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

_MIN_OUTPUT_LINES_FOR_NOVELTY: int = 20
_MIN_TUPLE_LEN_TWO: int = 2
_MIN_TUPLE_LEN_FOUR: int = 4
_KIBIBYTE: float = 1024.0
_HISTORY_MAXLEN: int = 256


@runtime_checkable
class _LivenessProc(Protocol):
    @property
    def pid(self) -> int: ...

    def children(self, *, recursive: bool = False) -> Sequence[_LivenessProc]: ...

    def cpu_times(self) -> object: ...

    def io_counters(self) -> object: ...

    def num_ctx_switches(self) -> object: ...

    def create_time(self) -> float: ...


@runtime_checkable
class _CpuTimesObj(Protocol):
    user: float
    system: float


@runtime_checkable
class _EndedChildrenTimesObj(Protocol):
    children_user: float
    children_system: float


@runtime_checkable
class _IoCountersObj(Protocol):
    read_bytes: int | float
    write_bytes: int | float


@runtime_checkable
class _CtxSwitchesObj(Protocol):
    voluntary: int | float


class _OutputEvidence(NamedTuple):
    emitted_at: float
    line: str


OutputEvidence = _OutputEvidence


class _PsutilModuleLike(Protocol):
    Process: Callable[[int], _LivenessProc]


class _PsutilProcessAdapter:
    __slots__ = ("_proc",)

    def __init__(self, proc: LivenessProc) -> None:
        self._proc = proc

    @property
    def pid(self) -> int:
        return self._proc.pid

    def children(self, *, recursive: bool = False) -> Sequence[LivenessProc]:
        try:
            raw_children = self._proc.children(recursive=recursive)
        except TypeError:
            raw_children = self._proc.children()
        return [_PsutilProcessAdapter(c) for c in raw_children]

    def cpu_times(self) -> object:
        return self._proc.cpu_times()

    def io_counters(self) -> object:
        return self._proc.io_counters()

    def num_ctx_switches(self) -> object:
        return self._proc.num_ctx_switches()

    def create_time(self) -> float:
        return self._proc.create_time()


class _PsutilModuleAdapter:
    __slots__ = (
        "Process",
        "_psutil",
    )

    def __init__(self, psutil_mod: _PsutilModuleLike) -> None:
        self._psutil = psutil_mod
        self.Process: Callable[[int], LivenessProc] = self._get_process

    def _get_process(self, pid: int) -> LivenessProc:
        return _PsutilProcessAdapter(self._psutil.Process(pid))


PsutilProcessAdapter = _PsutilProcessAdapter
PsutilModuleAdapter = _PsutilModuleAdapter
LivenessProc = _LivenessProc


def _extract_cpu_seconds(val: object) -> float:
    if isinstance(val, _CpuTimesObj):
        return float(val.user) + float(val.system)
    if isinstance(val, (tuple, list)) and len(val) >= _MIN_TUPLE_LEN_TWO:
        return float(val[0]) + float(val[1])
    if isinstance(val, (int, float)):
        return float(val)
    raise TypeError(f"Unrecognized cpu_times shape: {type(val)!r}")


def _extract_ended_children_cpu_seconds(val: object) -> float:
    if isinstance(val, _EndedChildrenTimesObj):
        return float(val.children_user) + float(val.children_system)
    return 0.0


def _extract_io_bytes(val: object) -> float:
    if isinstance(val, _IoCountersObj):
        return float(val.read_bytes) + float(val.write_bytes)
    if isinstance(val, dict):
        return float(val.get("read_bytes", 0.0)) + float(val.get("write_bytes", 0.0))
    if isinstance(val, (tuple, list)) and len(val) >= _MIN_TUPLE_LEN_FOUR:
        return float(val[2]) + float(val[3])
    if isinstance(val, (tuple, list)) and len(val) >= _MIN_TUPLE_LEN_TWO:
        return float(val[0]) + float(val[1])
    if isinstance(val, (int, float)):
        return float(val)
    raise TypeError(f"Unrecognized io_counters shape: {type(val)!r}")


def _extract_voluntary_ctx(val: object) -> float:
    if isinstance(val, _CtxSwitchesObj):
        return float(val.voluntary)
    if isinstance(val, dict):
        return float(val.get("voluntary", 0.0))
    if isinstance(val, (tuple, list)) and len(val) >= 1:
        return float(val[0])
    if isinstance(val, (int, float)):
        return float(val)
    raise TypeError(f"Unrecognized num_ctx_switches shape: {type(val)!r}")


def _collect_tree(
    root: _LivenessProc,
) -> tuple[list[_LivenessProc], set[int] | None]:
    try:
        children_seq = root.children(recursive=True)
        children = list(children_seq)
        child_pids: set[int] = {c.pid for c in children}
    except TypeError:
        pass
    except (PsutilError, OSError, RuntimeError, ValueError, AttributeError):
        return [root], None
    else:
        return [root, *children], child_pids

    try:
        procs: list[_LivenessProc] = [root]
        child_pids_set: set[int] = set()
        queue: list[_LivenessProc] = [root]
        while queue:
            curr = queue.pop(0)
            for c in curr.children():
                if c.pid not in child_pids_set and c.pid != root.pid:
                    child_pids_set.add(c.pid)
                    procs.append(c)
                    queue.append(c)
    except (PsutilError, OSError, RuntimeError, ValueError, AttributeError):
        return [root], None
    else:
        return procs, child_pids_set


def _compute_output_novelty(
    samples: Sequence[OutputEvidence],
    now: float,
    evidence_window_s: float,
) -> float | None:
    cutoff = now - evidence_window_s
    in_window = [sample.line for sample in samples if sample.emitted_at >= cutoff]
    if len(in_window) < _MIN_OUTPUT_LINES_FOR_NOVELTY:
        return None
    return len(set(in_window)) / float(len(in_window))


def _windowed_rate(
    history: deque[tuple[float, float]],
    now: float,
    current_total: float,
    evidence_window_s: float,
    *,
    cap_to_unit_interval: bool,
) -> float | None:
    cutoff = now - evidence_window_s
    while len(history) > 1 and history[1][0] <= cutoff:
        history.popleft()
    history.append((now, current_total))
    min_samples = 2
    if len(history) > min_samples and history[0][0] < cutoff:
        history.popleft()
    if len(history) < min_samples:
        return None
    oldest_ts, oldest_total = history[0]
    dt = now - oldest_ts
    if dt <= 0.0:
        return None
    delta = max(0.0, current_total - oldest_total)
    rate = delta / dt
    if cap_to_unit_interval:
        return min(1.0, max(0.0, rate))
    return max(0.0, rate)


class _CpuSeconds(NamedTuple):
    live: float
    with_ended_children: float


def _sum_cpu_seconds(procs: list[_LivenessProc]) -> _CpuSeconds | None:
    live = 0.0
    ended_children = 0.0
    for p in procs:
        try:
            times = p.cpu_times()
            live += _extract_cpu_seconds(times)
            ended_children += _extract_ended_children_cpu_seconds(times)
        except (
            PsutilError,
            OSError,
            RuntimeError,
            ValueError,
            AttributeError,
            TypeError,
        ):
            return None
    return _CpuSeconds(live, live + ended_children)


def _highest_in_window(
    history: deque[tuple[float, float]], now: float, total: float, evidence_window_s: float
) -> float:
    history.append((now, total))
    latest_two = 2
    while len(history) > latest_two and history[0][0] < now - evidence_window_s:
        history.popleft()
    return max(seen for _, seen in history)


def _sum_io_bytes(procs: list[_LivenessProc]) -> tuple[float | None, bool]:
    total = 0.0
    for p in procs:
        try:
            total += _extract_io_bytes(p.io_counters())
        except (
            PsutilError,
            OSError,
            RuntimeError,
            ValueError,
            AttributeError,
            TypeError,
        ):
            return None, False
    return total, True


def _sum_voluntary_ctx(procs: list[_LivenessProc]) -> tuple[float | None, bool]:
    total = 0.0
    for p in procs:
        try:
            total += _extract_voluntary_ctx(p.num_ctx_switches())
        except (
            PsutilError,
            OSError,
            RuntimeError,
            ValueError,
            AttributeError,
            TypeError,
        ):
            return None, False
    return total, True


class TreeSampler:
    __slots__ = (
        "_child_events_history",
        "_clock",
        "_config",
        "_cpu_history",
        "_ctx_history",
        "_io_history",
        "_prev_child_pids",
        "_psutil_module",
        "_start_time",
        "_tracked_root_pid",
        "_whole_cpu_history",
        "_whole_cpu_totals",
    )

    def __init__(
        self,
        psutil_module: _PsutilModuleLike,
        clock: Callable[[], float],
        config: LivenessConfig,
    ) -> None:
        self._psutil_module = psutil_module
        self._clock = clock
        self._config = config

        self._tracked_root_pid: int | None = None
        self._start_time: float | None = None

        self._prev_child_pids: set[int] | None = None
        self._child_events_history: deque[tuple[float, int]] = deque(maxlen=_HISTORY_MAXLEN)

        self._cpu_history: deque[tuple[float, float]] = deque(maxlen=_HISTORY_MAXLEN)
        self._whole_cpu_totals: deque[tuple[float, float]] = deque(maxlen=_HISTORY_MAXLEN)
        self._whole_cpu_history: deque[tuple[float, float]] = deque(maxlen=_HISTORY_MAXLEN)
        self._io_history: deque[tuple[float, float]] = deque(maxlen=_HISTORY_MAXLEN)
        self._ctx_history: deque[tuple[float, float]] = deque(maxlen=_HISTORY_MAXLEN)

    def _reset_tracked_pid_state(self, root_pid: int) -> None:
        self._tracked_root_pid = root_pid
        self._start_time = None
        self._prev_child_pids = None
        self._child_events_history.clear()
        self._clear_cpu_history()
        self._io_history.clear()
        self._ctx_history.clear()

    def _clear_cpu_history(self) -> None:
        self._cpu_history.clear()
        self._whole_cpu_totals.clear()
        self._whole_cpu_history.clear()

    def _determine_start_time(self, root: _LivenessProc | None, now: float) -> None:
        if self._start_time is not None:
            return
        tree_created: float | None = None
        if root is not None:
            try:
                c_time = float(root.create_time())
                if 0.0 <= c_time <= now:
                    tree_created = c_time
            except (PsutilError, OSError, RuntimeError, ValueError, AttributeError):
                tree_created = None
        if tree_created is not None:
            self._start_time = tree_created
        else:
            self._start_time = now

    def _sample_child_events(
        self,
        child_pids: set[int] | None,
        now: float,
    ) -> int | None:
        if child_pids is None:
            self._prev_child_pids = None
            return None

        if self._prev_child_pids is None:
            started = child_pids
            exited: set[int] = set()
        else:
            started = child_pids - self._prev_child_pids
            exited = self._prev_child_pids - child_pids
        events_count = len(started) + len(exited)
        self._prev_child_pids = child_pids
        self._child_events_history.append((now, events_count))

        cutoff = now - self._config.evidence_window_s
        return sum(cnt for ts, cnt in self._child_events_history if ts >= cutoff)

    def _sample_cpu_ratios(
        self,
        procs: list[_LivenessProc],
        now: float,
    ) -> tuple[float | None, float | None]:
        seconds = _sum_cpu_seconds(procs)
        if seconds is None:
            return None, None
        window_s = self._config.evidence_window_s
        live = _windowed_rate(
            self._cpu_history, now, seconds.live, window_s, cap_to_unit_interval=True
        )
        whole = _windowed_rate(
            self._whole_cpu_history,
            now,
            _highest_in_window(self._whole_cpu_totals, now, seconds.with_ended_children, window_s),
            window_s,
            cap_to_unit_interval=True,
        )
        return live, whole

    def _sample_io_bytes_per_s(
        self,
        procs: list[_LivenessProc],
        now: float,
    ) -> float | None:
        total, ok = _sum_io_bytes(procs)
        if not ok or total is None:
            return None
        rate = _windowed_rate(
            self._io_history,
            now,
            total,
            self._config.evidence_window_s,
            cap_to_unit_interval=False,
        )
        if rate is None:
            return None
        return rate / _KIBIBYTE

    def _sample_voluntary_ctx(
        self,
        procs: list[_LivenessProc],
        now: float,
    ) -> float | None:
        total, ok = _sum_voluntary_ctx(procs)
        if not ok or total is None:
            return None
        return _windowed_rate(
            self._ctx_history,
            now,
            total,
            self._config.evidence_window_s,
            cap_to_unit_interval=False,
        )

    def sample(
        self,
        root_pid: int,
        last_output_at: float | None,
        output_samples: Sequence[OutputEvidence],
    ) -> LivenessWindow:
        now = float(self._clock())

        if self._tracked_root_pid != root_pid:
            self._reset_tracked_pid_state(root_pid)

        seconds_since_output: float | None
        if last_output_at is not None:
            seconds_since_output = max(0.0, now - float(last_output_at))
        else:
            seconds_since_output = None

        output_novelty = _compute_output_novelty(
            output_samples, now, self._config.evidence_window_s
        )

        try:
            root: _LivenessProc | None = self._psutil_module.Process(root_pid)
        except (PsutilError, OSError, RuntimeError, ValueError, AttributeError):
            root = None

        self._determine_start_time(root, now)
        elapsed_s = max(0.0, now - (self._start_time or now))

        if root is None:
            self._prev_child_pids = None
            self._clear_cpu_history()
            self._io_history.clear()
            self._ctx_history.clear()
            return LivenessWindow(
                seconds_since_output=seconds_since_output,
                cpu_ratio=None,
                io_bytes_per_s=None,
                child_events=None,
                output_novelty=output_novelty,
                voluntary_ctx_per_s=None,
                elapsed_s=elapsed_s,
            )

        procs, child_pids = _collect_tree(root)
        cpu_ratio, whole_cpu_ratio = self._sample_cpu_ratios(procs, now)

        return LivenessWindow(
            seconds_since_output=seconds_since_output,
            cpu_ratio=cpu_ratio,
            io_bytes_per_s=self._sample_io_bytes_per_s(procs, now),
            child_events=self._sample_child_events(child_pids, now),
            output_novelty=output_novelty,
            voluntary_ctx_per_s=self._sample_voluntary_ctx(procs, now),
            elapsed_s=elapsed_s,
            whole_cpu_ratio=whole_cpu_ratio,
        )


__all__ = [
    "OutputEvidence",
    "PsutilModuleAdapter",
    "PsutilProcessAdapter",
    "TreeSampler",
    "_LivenessProc",
    "_PsutilModuleLike",
]
