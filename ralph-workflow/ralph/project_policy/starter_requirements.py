from __future__ import annotations

from typing import TYPE_CHECKING

from ralph.project_policy import markers
from ralph.project_policy.guard_rows import (
    PolicyRows,
    control_rows,
    inventory_rows,
    plain_text,
)
from ralph.project_policy.starters import (
    PORTFOLIO_STARTER_NAME,
    STARTER_NAMES,
    read_starter,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from ralph.workspace.protocol import Workspace

_OUTCOME = "protected_outcome"


def _reworded(name: str, required: PolicyRows, declared: PolicyRows) -> Iterator[str]:
    for guard, requirement in required.items():
        row = declared.get(guard)
        outcome = plain_text(requirement[_OUTCOME])
        if row is None:
            yield f'- `{name}`, "{guard}" (no such row): "{outcome}"'
        elif (
            row.get("enforcement", "").startswith("deterministic:")
            and plain_text(row.get(_OUTCOME, "")) != outcome
        ):
            yield f'- `{name}`, "{guard}": "{outcome}"'


def reworded_requirements(workspace: Workspace) -> tuple[str, ...]:
    found: list[str] = []
    for name in STARTER_NAMES:
        path = f"{markers.CANONICAL_DIR}{name}"
        declared = inventory_rows(workspace.read(path)) if workspace.exists(path) else {}
        if declared:
            found += _reworded(name, inventory_rows(read_starter(name)), declared)
    if workspace.exists(markers.PORTFOLIO_PATH):
        controls = control_rows(workspace.read(markers.PORTFOLIO_PATH))
        if controls:
            required = control_rows(read_starter(PORTFOLIO_STARTER_NAME))
            found += _reworded(PORTFOLIO_STARTER_NAME, required, controls)
    return tuple(found)


__all__ = ["reworded_requirements"]
