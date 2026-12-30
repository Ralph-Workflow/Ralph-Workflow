from __future__ import annotations

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Collection
    from pathlib import Path

CACHE_DIRS: frozenset[str] = frozenset({"__pycache__"})


def lies_in_skipped_dir(path: Path, root: Path, skipped: Collection[str]) -> bool:
    return any(part in skipped for part in path.relative_to(root).parts)


def python_files(root: Path, skipped: Collection[str] = CACHE_DIRS) -> tuple[Path, ...]:
    return tuple(
        path for path in sorted(root.rglob("*.py")) if not lies_in_skipped_dir(path, root, skipped)
    )


def skip_root(named: Path, base: Path) -> Path:
    if named.is_relative_to(base):
        return base
    return named if named.is_dir() else named.parent


def report_too_few_files(root: Path, found: int, minimum: int = 1) -> bool:
    if found >= minimum:
        return False
    sys.stderr.write(
        f"found only {found} Python files under {root} (expected at least {minimum}), "
        "so nothing can be said about the tree\n"
    )
    return True
