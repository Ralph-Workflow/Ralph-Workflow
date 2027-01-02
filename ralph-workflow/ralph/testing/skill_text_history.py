from __future__ import annotations

import ast
import hashlib
from typing import TYPE_CHECKING

from ralph.checked_accessors import as_object_dict, as_sequence, as_str

if TYPE_CHECKING:
    from collections.abc import Mapping

HISTORY_FILE = "ralph/skills/_shipped_texts.py"


def parse_history(source: str) -> dict[str, tuple[str, ...]]:
    for node in ast.parse(source).body:
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "SHIPPED_SKILL_TEXTS"
            and node.value is not None
        ):
            value: object = ast.literal_eval(node.value)
            return {
                name: tuple(as_str(digest) for digest in as_sequence(shipped))
                for name, shipped in as_object_dict(value).items()
            }
    return {}


def history_problems(
    *,
    texts: Mapping[str, str],
    history: Mapping[str, tuple[str, ...]],
    committed: Mapping[str, tuple[str, ...]],
) -> list[str]:
    problems: list[str] = []
    for name, text in sorted(texts.items()):
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if history.get(name, ())[-1:] != (digest,):
            problems.append(
                f"  {HISTORY_FILE}: the text of the skill {name} changed; "
                f'append "{digest}" to its entry'
            )
    for name, shipped in sorted(committed.items()):
        if history.get(name, ())[: len(shipped)] != shipped:
            problems.append(
                f"  {HISTORY_FILE}: the entry of {name} lost or changed a committed text; "
                "restore it and only append"
            )
    return problems


__all__ = ["HISTORY_FILE", "history_problems", "parse_history"]
