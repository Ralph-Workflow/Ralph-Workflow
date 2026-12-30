from __future__ import annotations

from dataclasses import dataclass
from typing import Final

_NOT_A_VIOLATION_EXIT_CODES: Final[frozenset[int]] = frozenset({0, 124, 126, 127})
_FIRST_SIGNAL_EXIT_CODE: Final[int] = 128


@dataclass(frozen=True, slots=True)
class CommandOutcome:
    command: str
    exit_code: int | None
    duration_seconds: float
    policy_content_hash: str
    wiring: str | None = None
    guard: str | None = None
    probe: str | None = None
    seed_exit_code: int | None = None
    clean_exit_code: int | None = None
    product_violation: str | None = None
    missing_dependency: str | None = None

    @property
    def proven_on_a_seed(self) -> bool:
        return (
            self.seed_exit_code is not None
            and self.seed_exit_code not in _NOT_A_VIOLATION_EXIT_CODES
            and self.seed_exit_code < _FIRST_SIGNAL_EXIT_CODE
            and self.clean_exit_code == 0
        )

    @property
    def verified(self) -> bool:
        if self.seed_exit_code is None:
            return self.exit_code == 0
        return self.proven_on_a_seed and (
            self.exit_code in {0, None} or self.product_violation is not None
        )

    @property
    def residual_blocker(self) -> str | None:
        if self.missing_dependency is not None:
            return f"{self.command}: missing dependency: {self.missing_dependency}"
        if self.product_violation is not None and self.verified:
            return f"{self.command}: product violation: {self.product_violation}"
        return None


__all__ = ["CommandOutcome"]
