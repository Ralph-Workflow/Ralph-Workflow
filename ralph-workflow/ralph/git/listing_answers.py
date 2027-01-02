from __future__ import annotations

from typing import Final

__all__ = ["WITH_A_HEADER", "changes_in"]

WITH_A_HEADER: Final = ("--branch", "--no-ahead-behind")
_HEADER: Final = "## "


def is_cut_off(listing: str, end: str = "\0") -> bool:
    return bool(listing) and not listing.endswith(end)


def changes_in(status: str, end: str = "\0") -> str | None:
    header, found, changes = status.partition(end)
    if not found or not header.startswith(_HEADER) or is_cut_off(changes, end):
        return None
    return changes
