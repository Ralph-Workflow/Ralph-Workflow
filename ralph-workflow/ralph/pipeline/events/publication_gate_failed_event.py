from __future__ import annotations

from dataclasses import dataclass

from ralph.pipeline.gate_ending import GateEnding


@dataclass(frozen=True)
class PublicationGateFailed:
    phase: str
    detail: str
    ending: GateEnding = GateEnding.RED


__all__ = ["PublicationGateFailed"]
