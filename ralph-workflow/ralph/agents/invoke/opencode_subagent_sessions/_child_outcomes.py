from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast
from urllib.parse import quote

from ralph.checked_accessors import as_object_dict, loads_json

if TYPE_CHECKING:
    from pathlib import Path

_CHILDREN_QUERY = (
    "SELECT s.title, (SELECT m.data FROM message AS m WHERE m.session_id = s.id "
    "ORDER BY m.time_created DESC, m.id DESC LIMIT 1) "
    "FROM session AS s WHERE s.parent_id = ? ORDER BY s.time_created ASC, s.id ASC"
)


@dataclass(frozen=True)
class OpenCodeChildOutcomes:
    finished: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()
    unfinished: tuple[str, ...] = ()


def _outcome(message: object) -> str:
    if not isinstance(message, str):
        return "unfinished"
    try:
        data = as_object_dict(loads_json(message))
    except (ValueError, TypeError):
        return "unfinished"
    if data.get("error"):
        return "failed"
    ended = data.get("role") == "assistant" and data.get("finish") == "stop"
    return "finished" if ended else "unfinished"


def read_child_outcomes(db_path: Path, parent_session_id: str) -> OpenCodeChildOutcomes | None:
    if not db_path.is_file():
        return None
    try:
        with closing(
            sqlite3.connect(f"file:{quote(str(db_path))}?mode=ro", uri=True, timeout=0.5)
        ) as connection:
            rows = cast(
                "list[tuple[object, ...]]",
                connection.execute(_CHILDREN_QUERY, (parent_session_id,)).fetchall(),
            )
    except sqlite3.Error:
        return None
    titles: dict[str, list[str]] = {"finished": [], "failed": [], "unfinished": []}
    for title, message in rows:
        titles[_outcome(message)].append(str(title))
    return OpenCodeChildOutcomes(
        finished=tuple(titles["finished"]),
        failed=tuple(titles["failed"]),
        unfinished=tuple(titles["unfinished"]),
    )


__all__ = ["OpenCodeChildOutcomes", "read_child_outcomes"]
