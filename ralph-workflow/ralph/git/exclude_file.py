from __future__ import annotations

from pathlib import Path, PurePath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from git import Repo

__all__ = ["exact_pattern", "exclude_file_of"]


def exclude_file_of(repo: Repo) -> Path:
    return Path(repo.common_dir) / "info" / "exclude"


def exact_pattern(path: str) -> str:
    name = PurePath(path).as_posix()
    return "/" + "".join(f"\\{char}" if char in "\\*?[ " else char for char in name)
