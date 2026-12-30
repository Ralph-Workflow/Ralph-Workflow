from __future__ import annotations

import tomllib
from typing import TYPE_CHECKING, cast

from ralph.project_policy import markers
from ralph.project_policy._guard_inventory import _parse_guard_inventory
from ralph.project_policy.starters import (
    PORTFOLIO_STARTER_NAME,
    STARTER_NAMES,
    read_starter,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from ralph.workspace.protocol import Workspace

_Rows = dict[str, dict[str, str]]

_OUTCOME = "protected_outcome"


def _plain(text: str) -> str:
    return " ".join(text.replace("``", "`").split())


def _inventory(content: str) -> _Rows:
    return {_plain(row["guard"]): row for row in _parse_guard_inventory(content)}


def _controls(content: str) -> _Rows:
    try:
        portfolio: dict[str, object] = tomllib.loads(content)
    except ValueError:
        return {}
    controls = portfolio.get("controls")
    if not isinstance(controls, list):
        return {}
    rows = (
        {key: str(value) for key, value in cast("Mapping[str, object]", control).items()}
        for control in cast("list[object]", controls)
        if isinstance(control, dict)
    )
    return {row["id"]: row for row in rows if "id" in row}


def _reworded(name: str, required: _Rows, declared: _Rows) -> Iterator[str]:
    for guard, requirement in required.items():
        row = declared.get(guard)
        outcome = _plain(requirement[_OUTCOME])
        if row is None:
            yield f'- `{name}`, "{guard}" (no such row): "{outcome}"'
        elif (
            row.get("enforcement", "").startswith("deterministic:")
            and _plain(row.get(_OUTCOME, "")) != outcome
        ):
            yield f'- `{name}`, "{guard}": "{outcome}"'


def reworded_requirements(workspace: Workspace) -> tuple[str, ...]:
    found: list[str] = []
    for name in STARTER_NAMES:
        path = f"{markers.CANONICAL_DIR}{name}"
        declared = _inventory(workspace.read(path)) if workspace.exists(path) else {}
        if declared:
            found += _reworded(name, _inventory(read_starter(name)), declared)
    if workspace.exists(markers.PORTFOLIO_PATH):
        controls = _controls(workspace.read(markers.PORTFOLIO_PATH))
        if controls:
            required = _controls(read_starter(PORTFOLIO_STARTER_NAME))
            found += _reworded(PORTFOLIO_STARTER_NAME, required, controls)
    return tuple(found)


__all__ = ["reworded_requirements"]
