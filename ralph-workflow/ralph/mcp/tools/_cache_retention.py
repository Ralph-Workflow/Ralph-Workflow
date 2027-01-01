from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path


@dataclass(frozen=True)
class CachePruneResult:
    removed_paths: tuple[Path, ...]
    retained_bytes: int


@dataclass(frozen=True)
class _CacheEntry:
    path: Path
    size_bytes: int
    mtime_ns: int


def prune_cache_files(
    files: Iterable[Path],
    *,
    max_total_bytes: int,
    max_files: int | None = None,
    oldest_mtime: float = 0.0,
    keep_paths: Iterable[Path] = (),
    is_in_use: Callable[[Path], bool] | None = None,
) -> CachePruneResult:
    entries = _read_cache_entries(files)
    total_bytes = sum(entry.size_bytes for entry in entries)
    excess_files = 0 if max_files is None else len(entries) - max_files
    outdated = {entry.path for entry in entries if entry.mtime_ns < oldest_mtime * 1e9}
    if total_bytes <= max_total_bytes and excess_files <= 0 and not outdated:
        return CachePruneResult(removed_paths=(), retained_bytes=total_bytes)

    keep_resolved = {_resolve_path(path) for path in keep_paths}
    removed: list[Path] = []
    for entry in sorted(entries, key=_cache_entry_sort_key):
        within_limits = total_bytes <= max_total_bytes and len(removed) >= excess_files
        if within_limits and entry.path not in outdated:
            break
        if _resolve_path(entry.path) in keep_resolved:
            continue
        if is_in_use is not None and is_in_use(entry.path):
            continue
        try:
            entry.path.unlink()
        except OSError:
            continue
        total_bytes -= entry.size_bytes
        removed.append(entry.path)

    return CachePruneResult(removed_paths=tuple(removed), retained_bytes=total_bytes)


def files_within(files: Iterable[Path], *, max_total_bytes: int) -> list[Path]:
    kept: list[Path] = []
    room = max_total_bytes
    for entry in _read_cache_entries(files):
        room -= entry.size_bytes
        if room < 0:
            break
        kept.append(entry.path)
    return kept


def _cache_entry_sort_key(entry: _CacheEntry) -> tuple[int, str]:
    return (entry.mtime_ns, str(entry.path))


def _read_cache_entries(files: Iterable[Path]) -> list[_CacheEntry]:
    entries: list[_CacheEntry] = []
    for path in files:
        try:
            stat = path.stat()
        except OSError:
            continue
        if not path.is_file():
            continue
        entries.append(
            _CacheEntry(
                path=path,
                size_bytes=stat.st_size,
                mtime_ns=stat.st_mtime_ns,
            )
        )
    return entries


def _resolve_path(path: Path) -> Path:
    try:
        return path.resolve(strict=False)
    except OSError:
        return path.absolute()


__all__ = ["CachePruneResult", "files_within", "prune_cache_files"]
