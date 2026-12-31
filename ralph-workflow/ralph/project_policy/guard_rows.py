from __future__ import annotations

import tomllib
from typing import TYPE_CHECKING, cast

from ralph.project_policy._guard_inventory import _parse_guard_inventory

if TYPE_CHECKING:
    from collections.abc import Mapping

PolicyRow = dict[str, str]
PolicyRows = dict[str, PolicyRow]


def plain_text(text: str) -> str:
    return " ".join(text.replace("``", "`").split())


def listed_guards(content: str) -> list[PolicyRow]:
    return _parse_guard_inventory(content)


def inventory_rows(content: str) -> PolicyRows:
    return {plain_text(row["guard"]): row for row in listed_guards(content)}


def listed_controls(content: str) -> list[PolicyRow]:
    try:
        portfolio: dict[str, object] = tomllib.loads(content)
    except ValueError:
        return []
    controls = portfolio.get("controls")
    if not isinstance(controls, list):
        return []
    return [
        {key: str(value) for key, value in cast("Mapping[str, object]", control).items()}
        for control in cast("list[object]", controls)
        if isinstance(control, dict)
    ]


def control_rows(content: str) -> PolicyRows:
    return {row["id"]: row for row in listed_controls(content) if "id" in row}


__all__ = [
    "PolicyRows",
    "control_rows",
    "inventory_rows",
    "listed_controls",
    "listed_guards",
    "plain_text",
]
