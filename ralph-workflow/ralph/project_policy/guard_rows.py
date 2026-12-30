from __future__ import annotations

import tomllib
from typing import TYPE_CHECKING, cast

from ralph.project_policy._guard_inventory import _parse_guard_inventory

if TYPE_CHECKING:
    from collections.abc import Mapping

PolicyRows = dict[str, dict[str, str]]


def plain_text(text: str) -> str:
    return " ".join(text.replace("``", "`").split())


def inventory_rows(content: str) -> PolicyRows:
    return {plain_text(row["guard"]): row for row in _parse_guard_inventory(content)}


def control_rows(content: str) -> PolicyRows:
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


__all__ = ["PolicyRows", "control_rows", "inventory_rows", "plain_text"]
