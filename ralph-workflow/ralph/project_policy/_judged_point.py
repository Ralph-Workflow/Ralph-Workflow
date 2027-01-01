from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from ralph.checked_accessors import as_object_dict, as_object_list, as_str, optional_str

_CLOSED: Final = frozenset({"caught", "repaired"})


@dataclass(frozen=True)
class JudgedPoint:
    identifier: str
    state: str
    evidence: str
    kind: str = ""
    same_as: str = ""

    @property
    def closed(self) -> bool:
        return self.state in _CLOSED


def judged_points(content: object) -> tuple[JudgedPoint, ...]:
    if content is None:
        return ()
    entries = [as_object_dict(entry) for entry in as_object_list(content)]
    return tuple(
        JudgedPoint(
            as_str(entry["id"]),
            as_str(entry["state"]),
            as_str(entry["evidence"]),
            optional_str(entry.get("kind")) or "",
            optional_str(entry.get("same_as")) or "",
        )
        for entry in entries
    )
