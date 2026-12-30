from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PhaseTransitionDetail:
    previous_phase: str
    current_phase: str
    transition_context: dict[str, object] | None = None
    routing_note: str | None = None


__all__ = ["PhaseTransitionDetail"]
