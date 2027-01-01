from __future__ import annotations

import os
import platform
import threading
import time
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from queue import Empty, Queue
from typing import TYPE_CHECKING, Protocol

from loguru import logger

from ralph.agents.watch_refusal import (
    COUNT_TOOK_TOO_LONG,
    HOST_LIMIT_NEARLY_REACHED,
    TOO_MANY_FOLDERS,
    WatchRefusal,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_WATCH_LIMIT_PATH = Path("/proc/sys/fs/inotify/max_user_watches")

_PROC_PATH = Path("/proc")

PREDICTION_REUSE_SECONDS = 600.0

_MAX_REMEMBERED_WORKSPACES = 64

_PREDICTIONS: OrderedDict[str, tuple[float, WatchRefusal | None]] = OrderedDict()
_PREDICTION_LOCK = threading.Lock()

__all__ = [
    "CAPACITY_PROBE_BUDGET_SECONDS",
    "PREDICTION_REUSE_SECONDS",
    "DirectoryCounter",
    "call_within_budget",
    "inotify_watch_user_total",
    "process_inotify_watch_count",
    "refusal_to_watch",
    "watchable_directories",
]


class DirectoryCounter(Protocol):
    def __call__(self, workspace: Path, *, cap: int) -> int | None: ...


def _is_linux_host() -> bool:
    return platform.system() == "Linux"


def _read_inotify_watch_limit() -> int | None:
    if _is_linux_host():
        try:
            ceiling = _WATCH_LIMIT_PATH.read_text()
            return int(ceiling.strip())
        except OSError:
            return None
    return None


def _read_inotify_watch_user_total() -> int | None:
    if _is_linux_host():
        return inotify_watch_user_total()
    return None


def inotify_watch_user_total(proc: Path = _PROC_PATH) -> int | None:
    user_id = os.getuid()
    total = 0
    try:
        processes = [entry for entry in proc.iterdir() if entry.name.isdigit()]
    except OSError:
        return None
    for process in processes:
        try:
            if process.stat().st_uid != user_id:
                continue
        except OSError:
            continue
        total += _inotify_watches_of(process) or 0
    return total


def watchable_directories(
    top: str, leaves_out: Callable[[str], bool] | None = None
) -> Iterator[str]:
    yield top
    for root, names, _files in os.walk(top):
        if leaves_out is not None:
            names[:] = [name for name in names if not leaves_out(f"{root}/{name}")]
        names.sort()
        for name in names:
            directory = f"{root}/{name}"
            if not Path(directory).is_symlink():
                yield directory


@dataclass
class _Walk:
    deadline: float | None = None
    leaves_out: Callable[[str], bool] | None = None
    ran_out_of_time: bool = False
    per_folder: Counter[str] = field(default_factory=Counter)

    def largest_folder(self) -> tuple[str, int]:
        return next(iter(self.per_folder.most_common(1)), ("", 0))


def _count_watchable_directories(workspace: Path, cap: int, walk: _Walk) -> int | None:
    above = len(str(workspace)) + 1
    directory_count = 0
    try:
        for directory in watchable_directories(str(workspace), walk.leaves_out):
            directory_count += 1
            walk.per_folder[directory[above:].partition(os.sep)[0]] += 1
            if directory_count >= cap:
                return None
            if walk.deadline is not None and time.monotonic() >= walk.deadline:
                walk.ran_out_of_time = True
                return None
    except OSError:
        return None
    return directory_count


CAPACITY_PROBE_BUDGET_SECONDS = 10.0

PROCESS_WATCH_BUDGET = 50_000

_NOT_COUNTED_IN_TIME: WatchRefusal | None = WatchRefusal(COUNT_TOOK_TOO_LONG)

_PROBE_THREAD_NAME = "ralph-watch-capacity-probe"


class _ProbeFailed:
    pass


def call_within_budget[T](probe: Callable[[], T], fallback: T, budget_seconds: float) -> T:
    publication: Queue[T | _ProbeFailed] = Queue(maxsize=1)

    def _run_probe() -> None:
        try:
            publication.put(probe())
        except (OSError, RuntimeError, ValueError, AttributeError, TypeError):
            logger.opt(exception=True).debug("workspace watch capacity probe failed")
            publication.put(_ProbeFailed())

    worker = threading.Thread(target=_run_probe, name=_PROBE_THREAD_NAME, daemon=True)
    worker.start()
    try:
        answer = publication.get(timeout=budget_seconds)
    except Empty:
        return fallback
    if isinstance(answer, _ProbeFailed):
        return fallback
    return answer


def refusal_to_watch(
    workspace: Path,
    host_budget: int | None,
    directory_counter: DirectoryCounter | None,
    live_watch_total: int | None,
    budget_seconds: float = CAPACITY_PROBE_BUDGET_SECONDS,
    *,
    leaves_out: Callable[[str], bool] | None = None,
) -> WatchRefusal | None:
    measures_host = host_budget is None and directory_counter is None and live_watch_total is None
    key = str(workspace.absolute())
    now = time.monotonic()
    if measures_host:
        with _PREDICTION_LOCK:
            cached = _PREDICTIONS.get(key)
        if cached is not None and now - cached[0] < PREDICTION_REUSE_SECONDS:
            return cached[1]
    walk = _Walk(deadline=now + budget_seconds, leaves_out=leaves_out)

    def bounded_counter(workspace: Path, *, cap: int) -> int | None:
        return _count_watchable_directories(workspace, cap, walk)

    counter: DirectoryCounter = directory_counter or bounded_counter
    verdict = call_within_budget(
        lambda: _why_not_to_watch(workspace, host_budget, counter, live_watch_total, walk),
        fallback=_NOT_COUNTED_IN_TIME,
        budget_seconds=budget_seconds,
    )
    if measures_host:
        with _PREDICTION_LOCK:
            _PREDICTIONS[key] = (now, verdict)
            _PREDICTIONS.move_to_end(key)
            while len(_PREDICTIONS) > _MAX_REMEMBERED_WORKSPACES:
                _PREDICTIONS.popitem(last=False)
    return verdict


def _why_not_to_watch(
    workspace: Path,
    host_budget: int | None,
    counter: DirectoryCounter,
    live_watch_total: int | None,
    walk: _Walk,
) -> WatchRefusal | None:
    budget = host_budget if host_budget is not None else _read_inotify_watch_limit()
    if budget is None:
        return None
    wd_total = (
        live_watch_total
        if live_watch_total is not None
        else (_read_inotify_watch_user_total() or 0)
    )
    walk_cap = min(budget, PROCESS_WATCH_BUDGET) + 1
    counted = counter(workspace, cap=walk_cap)
    if walk.ran_out_of_time:
        return WatchRefusal(COUNT_TOOK_TOO_LONG)
    too_many = counted is None or counted > PROCESS_WATCH_BUDGET
    if too_many and budget > PROCESS_WATCH_BUDGET:
        largest, folders = walk.largest_folder()
        return WatchRefusal(
            TOO_MANY_FOLDERS,
            limit=PROCESS_WATCH_BUDGET,
            largest_folder=largest,
            folders_in_it=folders,
        )
    if counted is None or wd_total + counted >= budget:
        return WatchRefusal(HOST_LIMIT_NEARLY_REACHED, limit=budget)
    return None


def process_inotify_watch_count(proc_self: Path = _PROC_PATH / "self") -> int | None:
    return _inotify_watches_of(proc_self) if _is_linux_host() else None


def _inotify_watches_of(process: Path) -> int | None:
    total = 0
    try:
        descriptors = list((process / "fd").iterdir())
    except OSError:
        return None
    for descriptor in descriptors:
        try:
            if str(descriptor.readlink()) != "anon_inode:inotify":
                continue
            info = (process / "fdinfo" / descriptor.name).read_text()
        except OSError:
            continue
        total += sum(1 for line in info.splitlines() if line.startswith("inotify "))
    return total
