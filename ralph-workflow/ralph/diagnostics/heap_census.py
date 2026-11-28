from __future__ import annotations

import gc
import os
import signal
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast

from loguru import logger

from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import atomic_write_text_if_changed

if TYPE_CHECKING:
    from types import FrameType

HEAP_CENSUS_TOP_TYPES: Final[int] = 60
DEFAULT_HEAP_CENSUS_DIR: Final[Path] = Path(tempfile.gettempdir()) / "ralph-heap-census"

type SignalHandler = signal.Handlers | int | None | object


def census_path(directory: Path, pid: int) -> Path:
    return directory / f"heap-census-{pid}.txt"


def _type_name(value: object) -> str:
    kind = type(value)
    return f"{kind.__module__}.{kind.__qualname__}"


def heap_census_text() -> str:
    objects = cast("list[object]", gc.get_objects())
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
    return "\n".join([header, *rows]) + "\n"


def write_heap_census(directory: Path) -> Path:
    DEFAULT_FILE_BACKEND.mkdir(directory, parents=True, exist_ok=True)
    target = census_path(directory, os.getpid())
    atomic_write_text_if_changed(
        DEFAULT_FILE_BACKEND,
        target,
        heap_census_text(),
        tmp_path=target.with_name(f".{target.name}.tmp"),
    )
    return target


def log_heap_census(directory: Path = DEFAULT_HEAP_CENSUS_DIR) -> None:
    try:
        logger.info("heap census written to {}", write_heap_census(directory))
    except OSError as exc:
        logger.warning("heap census could not be written to {}: {}", directory, exc)


def install_heap_census(directory: Path = DEFAULT_HEAP_CENSUS_DIR) -> SignalHandler | None:
    def _on_signal(_signum: int, _frame: FrameType | None) -> None:
        log_heap_census(directory)

    try:
        return signal.signal(signal.SIGUSR2, _on_signal)
    except ValueError:
        return None


__all__ = [
    "DEFAULT_HEAP_CENSUS_DIR",
    "HEAP_CENSUS_TOP_TYPES",
    "census_path",
    "heap_census_text",
    "install_heap_census",
    "log_heap_census",
    "write_heap_census",
]
