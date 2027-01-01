from __future__ import annotations

import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    Reader = Callable[[Path], str]

_OWN_GROUP: Final[Path] = Path("/proc/self/cgroup")
_ALL_GROUPS: Final[Path] = Path("/sys/fs/cgroup")
_LIMITS: Final[tuple[str, ...]] = ("high", "max")
_MICROSECONDS: Final[float] = 1_000_000.0
_MEBIBYTE: Final[int] = 1024 * 1024
_SHOW_LIMIT: Final[str] = f'{{ print ($1 == "max" ? "none" : int($1 / {_MEBIBYTE}) " MiB") }}'


@dataclass(frozen=True)
class MemoryStall:
    seconds: float
    limit_bytes: int
    limit_file: str


class _Limit(NamedTuple):
    file: Path
    size: int


class _Snapshot(NamedTuple):
    group: Path
    stalled: int
    reached: dict[_Limit, int]


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _own_group(read: Reader) -> Path:
    entry = next(line for line in read(_OWN_GROUP).splitlines() if line.startswith("0::/"))
    name = Path(entry.removeprefix("0::/"))
    if ".." in name.parts:
        raise ValueError("the group lies outside the visible tree")
    return _ALL_GROUPS / name


def _stalled(group: Path, read: Reader) -> int:
    lines = read(group / "memory.pressure").splitlines()
    full = next(line for line in lines if line.startswith("full "))
    return int(full.rpartition("total=")[2])


def _limits(group: Path, read: Reader) -> Iterator[_Limit]:
    for name in _LIMITS:
        file = group / f"memory.{name}"
        try:
            yield _Limit(file, int(read(file)))
        except (OSError, ValueError):
            continue


def _groups(own: Path) -> list[Path]:
    return [own, *(group for group in own.parents if group.is_relative_to(_ALL_GROUPS))]


def _times_reached(limit: _Limit, read: Reader) -> int | None:
    name = limit.file.name.removeprefix("memory.")
    try:
        for line in read(limit.file.with_name("memory.events.local")).splitlines():
            event, _, count = line.partition(" ")
            if event == name:
                return int(count)
    except (OSError, ValueError):
        return None
    return None


def _snapshot(read: Reader) -> _Snapshot | None:
    try:
        own = _own_group(read)
        stalled = _stalled(own, read)
    except (OSError, ValueError, StopIteration):
        return None
    limits = [limit for group in _groups(own) for limit in _limits(group, read)]
    counts = {limit: _times_reached(limit, read) for limit in limits}
    return _Snapshot(
        own, stalled, {limit: count for limit, count in counts.items() if count is not None}
    )


def start_memory_meter(read: Reader = _read_text) -> Callable[[], MemoryStall | None]:
    before = _snapshot(read)

    def stall_since_the_start() -> MemoryStall | None:
        after = _snapshot(read) if before is not None else None
        if before is None or after is None or after.group != before.group:
            return None
        if after.reached.keys() != before.reached.keys():
            return None
        grown = {limit: count - before.reached[limit] for limit, count in after.reached.items()}
        stalled = after.stalled - before.stalled
        reached = next((limit for limit, times in grown.items() if times > 0), None)
        restarted = any(times < 0 for times in grown.values())
        if stalled <= 0 or reached is None or restarted:
            return None
        return MemoryStall(stalled / _MICROSECONDS, reached.size, str(reached.file))

    return stall_since_the_start


def memory_watch_command(read: Reader = _read_text) -> str:
    now = _snapshot(read)
    if now is None or not now.reached:
        return ""
    _size, file = min((limit.size, limit.file) for limit in now.reached)
    pressure = shlex.quote(str(now.group / "memory.pressure"))
    used = shlex.quote(str(file.with_name("memory.current")))
    allowed = shlex.quote(str(file))
    return (
        f'grep ^full {pressure}; echo "$(( $(cat {used}) / {_MEBIBYTE} )) MiB used, '
        f"limit $(awk '{_SHOW_LIMIT}' {allowed})\""
    )


__all__ = ["MemoryStall", "memory_watch_command", "start_memory_meter"]
