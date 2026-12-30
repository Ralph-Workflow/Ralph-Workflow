from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Collection
    from pathlib import Path

CACHE_DIRS: frozenset[str] = frozenset({"__pycache__"})


class TooFewFilesToAuditError(SystemExit):
    def __init__(self, root: Path, found: int, minimum: int) -> None:
        super().__init__(
            f"found only {found} files to audit under {root} (expected at least {minimum}), "
            "so nothing can be said about the tree"
        )


def require_files[Files: Collection[object]](root: Path, files: Files, minimum: int = 1) -> Files:
    if len(files) < minimum:
        raise TooFewFilesToAuditError(root, len(files), minimum)
    return files


def lies_in_skipped_dir(path: Path, root: Path, skipped: Collection[str]) -> bool:
    return any(part in skipped for part in path.relative_to(root).parts)


def python_files(
    root: Path, skipped: Collection[str] = CACHE_DIRS, *, minimum: int = 1
) -> list[Path]:
    found = [
        path for path in sorted(root.rglob("*.py")) if not lies_in_skipped_dir(path, root, skipped)
    ]
    return require_files(root, found, minimum)


def skip_root(named: Path, base: Path) -> Path:
    if named.is_relative_to(base):
        return base
    return named if named.is_dir() else named.parent
