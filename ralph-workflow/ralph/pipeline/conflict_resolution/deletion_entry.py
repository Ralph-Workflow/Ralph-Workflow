from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from ralph.checked_accessors import as_object_dict, as_str, loads_json

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping
    from pathlib import Path

MAIN_SIDES: Final[tuple[int, int]] = (2, 3)


@dataclass(frozen=True)
class DeletionEntry:
    path: str
    now_in: Mapping[int, tuple[str, ...]]
    reason: str

    def problem(self, root: Path, files: Collection[str]) -> str:
        if not self.reason.strip():
            return "its entry gives no reason"
        for name in (name for names in self.now_in.values() for name in names):
            if name not in files:
                return (
                    f"its entry names `{name}`, which was no project file when the conflict began"
                )
            if not (root / name).is_file():
                return f"its entry names `{name}`, which does not exist any more"
        return ""


def empty_declaration(stop: str) -> str:
    fields: dict[str, object] = {"stop": stop, "deletions": list[object]()}
    return json.dumps(fields, indent=2) + "\n"


def parse_declaration(text: str, *, stop: str) -> dict[str, DeletionEntry]:
    fields: dict[str, object] = as_object_dict(loads_json(text))
    if as_str(fields["stop"]) != stop:
        raise ValueError("the declaration belongs to another conflict")
    listed = fields["deletions"]
    if not isinstance(listed, list):
        raise TypeError("`deletions` is not a list")
    entries = [_entry(as_object_dict(item)) for item in listed]
    return {entry.path: entry for entry in entries}


def _entry(item: dict[str, object]) -> DeletionEntry:
    return DeletionEntry(
        path=as_str(item["path"]),
        now_in={side: _names(item[f"version_{side}_is_now_in"]) for side in MAIN_SIDES},
        reason=" ".join(as_str(item["reason"]).split()),
    )


def _names(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise TypeError("`version_2_is_now_in` and `version_3_is_now_in` must be lists of paths")
    return tuple(as_str(name) for name in value)


__all__ = ["MAIN_SIDES", "DeletionEntry", "empty_declaration", "parse_declaration"]
