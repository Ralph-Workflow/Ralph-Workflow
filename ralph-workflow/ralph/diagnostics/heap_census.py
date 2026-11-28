from __future__ import annotations

import gc
import os
import signal
import sys
import tempfile
import time
import tracemalloc
from collections import Counter, deque
from collections.abc import Sized
from itertools import islice
from pathlib import Path
from types import FrameType
from typing import TYPE_CHECKING, Final, cast

from loguru import logger

from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import atomic_write_text_if_changed

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

HEAP_CENSUS_TOP_TYPES: Final[int] = 60
HEAP_CENSUS_TOP_CONTAINERS: Final[int] = 25
HEAP_CENSUS_HOLDERS: Final[int] = 3
ALLOCATION_TRACE_FRAMES: Final[int] = 1
ALLOCATION_GROWTH_TOP: Final[int] = 40
_ALLOCATION_BASELINE: deque[tracemalloc.Snapshot] = deque(maxlen=1)
_CONTAINER_TYPES: Final[tuple[type, ...]] = (list, dict, set, deque)
DEFAULT_HEAP_CENSUS_DIR: Final[Path] = Path(tempfile.gettempdir()) / "ralph-heap-census"

type SignalHandler = signal.Handlers | int | None | object


def census_path(directory: Path, pid: int) -> Path:
    return directory / f"heap-census-{pid}.txt"


def _type_name(value: object) -> str:
    kind = type(value)
    return f"{kind.__module__}.{kind.__qualname__}"


def tracked_objects() -> list[object]:
    return cast("list[object]", gc.get_objects())


def referrers_of(value: object) -> list[object]:
    return cast("list[object]", gc.get_referrers(value))


def heap_census_text(
    objects: list[object] | None = None,
    referrers: Callable[[object], list[object]] = referrers_of,
) -> str:
    objects = tracked_objects() if objects is None else objects
    counts: Counter[str] = Counter()
    sizes: Counter[str] = Counter()
    for value in objects:
        name = _type_name(value)
        counts[name] += 1
        sizes[name] += sys.getsizeof(value, 0)
    header = (
        f"pid {os.getpid()} at {time.strftime('%Y-%m-%dT%H:%M:%S')} tracked_objects {len(objects)} "
        f"tracked_bytes {sum(sizes.values())}"
    )
    rows = [
        f"{count} {sizes[name]} {name}" for name, count in counts.most_common(HEAP_CENSUS_TOP_TYPES)
    ]
    containers = [
        _container_row(length, value, objects, referrers) for length, value in _largest(objects)
    ]
    return "\n".join([header, *rows, *containers]) + "\n"


def _length(pair: tuple[int, object]) -> int:
    return pair[0]


def _largest(objects: list[object]) -> list[tuple[int, object]]:
    sized: list[tuple[int, object]] = [
        (len(value), value)
        for value in objects
        if type(value) in _CONTAINER_TYPES and isinstance(value, Sized)
    ]
    sized.sort(key=_length, reverse=True)
    return sized[:HEAP_CENSUS_TOP_CONTAINERS]


def _members(value: object) -> Iterable[object]:
    if type(value) is dict:
        return cast("dict[object, object]", value).values()
    return cast("Iterable[object]", value)


def _container_row(
    length: int,
    value: object,
    census: list[object],
    referrers: Callable[[object], list[object]],
) -> str:
    holders = [
        _type_name(holder)
        for holder in referrers(value)
        if holder is not census and not isinstance(holder, FrameType)
    ][:HEAP_CENSUS_HOLDERS]
    members = Counter(_type_name(member) for member in islice(_members(value), 200))
    held_by = ",".join(holders) or "-"
    holds = ",".join(f"{name}x{count}" for name, count in members.most_common(3)) or "-"
    return f"container {length} {_type_name(value)} held_by={held_by} holds={holds}"


def allocation_growth_path(directory: Path, pid: int) -> Path:
    return directory / f"allocation-growth-{pid}.txt"


def allocation_growth_text() -> str:
    stamp = f"pid {os.getpid()} at {time.strftime('%Y-%m-%dT%H:%M:%S')}"
    if not tracemalloc.is_tracing():
        tracemalloc.start(ALLOCATION_TRACE_FRAMES)
        _ALLOCATION_BASELINE.append(tracemalloc.take_snapshot())
        return f"{stamp} allocation tracing started; signal again to list what grew since now\n"
    if not _ALLOCATION_BASELINE:
        _ALLOCATION_BASELINE.append(tracemalloc.take_snapshot())
        return f"{stamp} allocation baseline recorded; signal again to list what grew since now\n"
    current, peak = tracemalloc.get_traced_memory()
    stats = tracemalloc.take_snapshot().compare_to(_ALLOCATION_BASELINE[0], "lineno")
    rows = [
        f"grew {stat.size_diff} {stat.count_diff} {stat.traceback[0].filename}:{stat.traceback[0].lineno}"
        for stat in stats
        if stat.size_diff > 0
    ][:ALLOCATION_GROWTH_TOP]
    header = f"{stamp} traced_bytes {current} traced_peak_bytes {peak}"
    return "\n".join([header, *rows]) + "\n"


def write_allocation_growth(directory: Path) -> Path:
    DEFAULT_FILE_BACKEND.mkdir(directory, parents=True, exist_ok=True)
    target = allocation_growth_path(directory, os.getpid())
    atomic_write_text_if_changed(
        DEFAULT_FILE_BACKEND,
        target,
        allocation_growth_text(),
        tmp_path=target.with_name(f".{target.name}.tmp"),
    )
    return target


def install_allocation_growth(directory: Path = DEFAULT_HEAP_CENSUS_DIR) -> SignalHandler | None:
    def _on_signal(_signum: int, _frame: FrameType | None) -> None:
        try:
            logger.info("allocation growth written to {}", write_allocation_growth(directory))
        except OSError as exc:
            logger.warning("allocation growth could not be written to {}: {}", directory, exc)

    try:
        return signal.signal(signal.SIGUSR1, _on_signal)
    except ValueError:
        return None


def write_heap_census(
    directory: Path,
    objects: Callable[[], list[object]] = tracked_objects,
    referrers: Callable[[object], list[object]] = referrers_of,
) -> Path:
    DEFAULT_FILE_BACKEND.mkdir(directory, parents=True, exist_ok=True)
    target = census_path(directory, os.getpid())
    atomic_write_text_if_changed(
        DEFAULT_FILE_BACKEND,
        target,
        heap_census_text(objects(), referrers),
        tmp_path=target.with_name(f".{target.name}.tmp"),
    )
    return target


def log_heap_census(
    directory: Path = DEFAULT_HEAP_CENSUS_DIR,
    objects: Callable[[], list[object]] = tracked_objects,
) -> None:
    try:
        logger.info("heap census written to {}", write_heap_census(directory, objects))
    except OSError as exc:
        logger.warning("heap census could not be written to {}: {}", directory, exc)


def install_heap_census(
    directory: Path = DEFAULT_HEAP_CENSUS_DIR,
    objects: Callable[[], list[object]] = tracked_objects,
) -> SignalHandler | None:
    def _on_signal(_signum: int, _frame: FrameType | None) -> None:
        log_heap_census(directory, objects)

    try:
        return signal.signal(signal.SIGUSR2, _on_signal)
    except ValueError:
        return None


__all__ = [
    "ALLOCATION_GROWTH_TOP",
    "ALLOCATION_TRACE_FRAMES",
    "DEFAULT_HEAP_CENSUS_DIR",
    "HEAP_CENSUS_HOLDERS",
    "HEAP_CENSUS_TOP_CONTAINERS",
    "HEAP_CENSUS_TOP_TYPES",
    "allocation_growth_path",
    "allocation_growth_text",
    "census_path",
    "heap_census_text",
    "install_allocation_growth",
    "install_heap_census",
    "log_heap_census",
    "referrers_of",
    "tracked_objects",
    "write_allocation_growth",
    "write_heap_census",
]
