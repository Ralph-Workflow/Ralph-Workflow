from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ralph.project_policy import markers
from ralph.project_policy.guard_rows import control_rows, inventory_rows, plain_text
from ralph.project_policy.starters import STARTER_NAMES

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ralph.workspace.protocol import Workspace

_DETERMINISTIC = "deterministic:"
_CRITERION = re.compile(r"Criterion:(.*?)(?:Expected observation:|$)", re.IGNORECASE | re.DOTALL)


def _spelling(text: str) -> str:
    return plain_text(text.replace("`", "").replace("\\", ""))


def _declared_guards(workspace: Workspace) -> tuple[str, ...]:
    rows = [
        row
        for name in STARTER_NAMES
        if workspace.exists(path := f"{markers.CANONICAL_DIR}{name}")
        for row in inventory_rows(workspace.read(path)).values()
    ]
    if workspace.exists(markers.PORTFOLIO_PATH):
        rows.extend(control_rows(workspace.read(markers.PORTFOLIO_PATH)).values())
    cells = (row.get("enforcement", "") for row in rows)
    commands = [
        _spelling(cell.removeprefix(_DETERMINISTIC))
        for cell in cells
        if cell.startswith(_DETERMINISTIC)
    ]
    return tuple(
        command
        for index, command in enumerate(commands)
        if command and command not in markers.PLACEHOLDER_TOKENS and command not in commands[:index]
    )


def guards_without_verdict(workspace: Workspace, verdicts: Sequence[str]) -> tuple[str, ...]:
    guards = _declared_guards(workspace)
    criteria = _spelling(
        "\n".join(match.group(1) for text in verdicts if (match := _CRITERION.search(text)))
    )
    named: set[str] = set()
    for guard in sorted(guards, key=len, reverse=True):
        criteria, count = re.subn(rf"(?<![\w./-]){re.escape(guard)}(?!\.?[\w/-])", "|", criteria)
        if count:
            named.add(guard)
    return tuple(guard for guard in guards if guard not in named)


__all__ = ["guards_without_verdict"]
