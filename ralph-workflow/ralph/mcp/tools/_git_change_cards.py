from __future__ import annotations

from typing import Final

_CONFLICT_CODES: Final = frozenset({"DD", "AU", "UD", "UA", "DU", "AA", "UU"})
_NUMSTAT_FIELD_COUNT: Final = 3
CONFLICT_NOTE: Final = (
    "Files marked conflicted were changed on both sides of a merge, rebase or stash, and the two "
    "sides are not reconciled yet. They are neither staged nor ready to commit."
)


def status_card(line: str) -> dict[str, object]:
    code = line[:2]
    card: dict[str, object] = {
        "path": line[3:].strip(),
        "code": code,
        "role": _role(code),
        "untracked": code == "??",
    }
    if card["role"] == "staged" and code[1:].strip():
        card["partly_staged"] = True
    return card


def _role(code: str) -> str:
    if code == "??":
        return "untracked"
    if code in _CONFLICT_CODES:
        return "conflicted"
    return "unstaged" if code[0] in " ?" else "staged"


def diff_cards(raw_and_numstat: str) -> list[dict[str, object]]:
    conflicted: set[str] = set()
    counts: dict[str, tuple[int, int]] = {}
    for line in raw_and_numstat.splitlines():
        if not line:
            break
        fields = line.split("\t")
        if line.startswith(":"):
            if _is_unmerged(fields[0]):
                conflicted.add(fields[-1])
                counts.setdefault(fields[-1], (0, 0))
            continue
        if len(fields) < _NUMSTAT_FIELD_COUNT:
            continue
        added, removed = counts.get(fields[2], (0, 0))
        counts[fields[2]] = (added + _count(fields[0]), removed + _count(fields[1]))
    return [
        {"path": path, "added": added, "removed": removed}
        | ({"conflicted": True} if path in conflicted else {})
        for path, (added, removed) in counts.items()
    ]


def _is_unmerged(raw_columns: str) -> bool:
    *_, result, status = raw_columns.split()
    if status == "U":
        return True
    return raw_columns.startswith("::") and not result.strip("0") and "D" not in status


def _count(value: str) -> int:
    return int(value) if value.isdecimal() else 0


__all__ = ["CONFLICT_NOTE", "diff_cards", "status_card"]
