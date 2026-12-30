from __future__ import annotations

from ralph.project_policy.markers import PLACEHOLDER_TOKENS

_DETERMINISTIC = "deterministic:"
_ADVISORY = "advisory:"
_FILE_HEADER = "+++ b/"


def _cells(row: str) -> list[str]:
    return [cell.strip() for cell in row.strip().strip("|").split("|")]


def _is_enforced(cells: list[str]) -> bool:
    return any(
        cell.startswith(_DETERMINISTIC)
        and cell.removeprefix(_DETERMINISTIC).strip().strip("`") not in PLACEHOLDER_TOKENS
        for cell in cells
    )


def _replacement(cells: list[str]) -> str:
    kinds = {_DETERMINISTIC: "a placeholder", _ADVISORY: "advisory"}
    return next(
        (name for kind, name in kinds.items() if any(cell.startswith(kind) for cell in cells)),
        "nothing",
    )


def downgraded_guards(diff: str) -> tuple[str, ...]:
    path = ""
    removed: dict[tuple[str, str], list[str]] = {}
    added: dict[tuple[str, str], list[str]] = {}
    for line in diff.splitlines():
        if line.startswith(_FILE_HEADER):
            path = line[len(_FILE_HEADER) :]
            continue
        if line.startswith(("---", "+++")) or line[1:2] != "|":
            continue
        cells = _cells(line[1:])
        if not cells or not cells[0]:
            continue
        side = removed if line[0] == "-" else added if line[0] == "+" else None
        if side is not None:
            side[(path, cells[0])] = cells
    return tuple(
        f"{path}: {row}: deterministic enforcement replaced by {_replacement(after)}"
        for (path, row), before in removed.items()
        if _is_enforced(before)
        and (after := added.get((path, row))) is not None
        and not _is_enforced(after)
    )


__all__ = ["downgraded_guards"]
