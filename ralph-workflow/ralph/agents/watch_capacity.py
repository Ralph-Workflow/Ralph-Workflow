from __future__ import annotations

import os
import platform
import threading
import time
from collections import OrderedDict
from pathlib import Path
from queue import Empty, Queue
from typing import TYPE_CHECKING, Protocol

from loguru import logger

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_WATCH_LIMIT_PATH = Path("/proc/sys/fs/inotify/max_user_watches")

_PROC_PATH = Path("/proc")

PREDICTION_REUSE_SECONDS = 600.0

_MAX_REMEMBERED_WORKSPACES = 64

_PREDICTIONS: OrderedDict[str, tuple[float, bool]] = OrderedDict()
_PREDICTION_LOCK = threading.Lock()

__all__ = [
    "CAPACITY_PROBE_BUDGET_SECONDS",
    "PREDICTION_REUSE_SECONDS",
    "DirectoryCounter",
    "call_within_budget",
    "inotify_watch_user_total",
    "process_inotify_watch_count",
    "watch_capacity_is_predicted",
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


def _count_watchable_directories(
    workspace: Path,
    cap: int,
    deadline: float | None = None,
    leaves_out: Callable[[str], bool] | None = None,
) -> int | None:
    directory_count = 0
    try:
        for _directory in watchable_directories(str(workspace), leaves_out):
            directory_count += 1
            if directory_count >= cap:
                return None
            if deadline is not None and time.monotonic() >= deadline:
                return None
    except OSError:
        return None
    return directory_count


CAPACITY_PROBE_BUDGET_SECONDS = 10.0

PROCESS_WATCH_BUDGET = 50_000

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


def watch_capacity_is_predicted(
    workspace: Path,
    host_budget: int | None,
    directory_counter: DirectoryCounter | None,
    live_watch_total: int | None,
    budget_seconds: float = CAPACITY_PROBE_BUDGET_SECONDS,
    *,
    leaves_out: Callable[[str], bool] | None = None,
) -> bool:
    measures_host = host_budget is None and directory_counter is None and live_watch_total is None
    key = str(workspace.absolute())
    now = time.monotonic()
    if measures_host:
        with _PREDICTION_LOCK:
            cached = _PREDICTIONS.get(key)
        if cached is not None and now - cached[0] < PREDICTION_REUSE_SECONDS:
            return cached[1]
    deadline = now + budget_seconds

    def bounded_counter(workspace: Path, *, cap: int) -> int | None:
        return _count_watchable_directories(workspace, cap, deadline, leaves_out)

    counter: DirectoryCounter = directory_counter or bounded_counter
    verdict = call_within_budget(
        lambda: _predict_watch_capacity(workspace, host_budget, counter, live_watch_total),
        fallback=True,
        budget_seconds=budget_seconds,
    )
    if measures_host:
        with _PREDICTION_LOCK:
            _PREDICTIONS[key] = (now, verdict)
            _PREDICTIONS.move_to_end(key)
            while len(_PREDICTIONS) > _MAX_REMEMBERED_WORKSPACES:
                _PREDICTIONS.popitem(last=False)
    return verdict


def _predict_watch_capacity(
    workspace: Path,
    host_budget: int | None,
    directory_counter: DirectoryCounter | None,
    live_watch_total: int | None,
) -> bool:
    budget = host_budget if host_budget is not None else _read_inotify_watch_limit()
    if budget is None:
        return False
    wd_total = (
        live_watch_total
        if live_watch_total is not None
        else (_read_inotify_watch_user_total() or 0)
    )
    counter = directory_counter or _count_watchable_directories
    walk_cap = min(budget, PROCESS_WATCH_BUDGET) + 1
    counted_directories = counter(workspace, cap=walk_cap)
    if counted_directories is None or counted_directories > PROCESS_WATCH_BUDGET:
        return True
    return wd_total + counted_directories >= budget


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
