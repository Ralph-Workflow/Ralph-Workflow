from __future__ import annotations

import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING, cast
from urllib.parse import quote

from ralph.checked_accessors import as_object_dict, loads_json

if TYPE_CHECKING:
    from pathlib import Path

_LAST_MESSAGES_QUERY = (
    "SELECT s.title, (SELECT m.data FROM message AS m WHERE m.session_id = s.id "
    "ORDER BY m.time_created DESC, m.id DESC LIMIT 1) "
    "FROM session AS s WHERE s.parent_id = ? ORDER BY s.time_created ASC, s.id ASC"
)


def _was_aborted(message: object) -> bool:
    if not isinstance(message, str):
        return False
    try:
        error = as_object_dict(as_object_dict(loads_json(message))["error"])
    except (ValueError, TypeError, KeyError):
        return False
    return error.get("name") == "MessageAbortedError"


def aborted_subagent_titles(db_path: Path, parent_session_id: str) -> tuple[str, ...]:
    if not db_path.is_file():
        return ()
    try:
        with closing(
            sqlite3.connect(f"file:{quote(str(db_path))}?mode=ro", uri=True, timeout=0.5)
        ) as connection:
            rows = cast(
                "list[tuple[object, ...]]",
                connection.execute(_LAST_MESSAGES_QUERY, (parent_session_id,)).fetchall(),
            )
    except sqlite3.Error:
        return ()
    return tuple(str(title) for title, message in rows if _was_aborted(message))


__all__ = ["aborted_subagent_titles"]
