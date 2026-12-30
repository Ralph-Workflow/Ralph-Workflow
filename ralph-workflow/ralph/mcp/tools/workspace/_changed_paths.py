from __future__ import annotations

from typing import NamedTuple


class ChangedPaths(NamedTuple):
    paths: frozenset[str]
    note: str | None

    def cover(self, path: str) -> bool:
        return path in self.paths or any(changed.startswith(f"{path}/") for changed in self.paths)
