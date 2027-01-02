from __future__ import annotations

from ralph.checked_accessors import as_int, as_mapping, as_str
from ralph.pipeline.memory_stall import MemoryStall


def stall_payload(stall: MemoryStall) -> dict[str, object]:
    return {
        "seconds": stall.seconds,
        "limit_bytes": stall.limit_bytes,
        "limit_file": stall.limit_file,
    }


def as_memory_stall(value: object) -> MemoryStall | None:
    if value is None:
        return None
    fields = as_mapping(value, field="memory_stall")
    return MemoryStall(
        seconds=as_seconds(fields["seconds"]),
        limit_bytes=as_int(fields["limit_bytes"], field="limit_bytes"),
        limit_file=as_str(fields["limit_file"], field="limit_file"),
    )


def as_names(value: object) -> tuple[str, ...]:
    return tuple(map(str, value)) if isinstance(value, list) else ()


def as_seconds(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return max(0.0, float(value))


__all__ = ["as_memory_stall", "as_names", "as_seconds", "stall_payload"]
