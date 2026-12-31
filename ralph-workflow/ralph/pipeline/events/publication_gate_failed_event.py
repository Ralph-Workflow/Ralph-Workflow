from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PublicationGateFailed:
    phase: str
    detail: str
    timed_out: bool = False


__all__ = ["PublicationGateFailed"]
