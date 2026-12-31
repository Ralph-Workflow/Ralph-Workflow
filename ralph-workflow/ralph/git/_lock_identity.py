from __future__ import annotations

from dataclasses import dataclass, replace


@dataclass(frozen=True, slots=True)
class LockIdentity:
    device: int
    inode: int
    changed_ns: int
    modified_ns: int
    size: int
    content: bytes

    def is_the_renamed(self, before: LockIdentity) -> bool:
        return replace(self, changed_ns=before.changed_ns) == before


__all__ = ["LockIdentity"]
