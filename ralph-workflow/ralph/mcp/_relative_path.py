from __future__ import annotations

from pathlib import PurePosixPath


def normalize_relative_path(path: str) -> str:
    normalized = str(PurePosixPath(path))
    if normalized in ("", "."):
        return ""
    return normalized
