from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CommitRecord:
    sha: str
    parents: tuple[str, ...]
    identity: str


__all__ = ["CommitRecord"]
