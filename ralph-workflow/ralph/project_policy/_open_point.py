from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Final

_MAX_TITLE_CHARS: Final = 160
_MAX_REPORTS: Final = 5
_CRITERION: Final = re.compile(
    r"Criterion:\s*(.*?)(?=\s*Expected observation:|$)", re.IGNORECASE | re.DOTALL
)


@dataclass(frozen=True)
class OpenPoint:
    number: int
    text: str
    sent_back: bool = False
    reports: tuple[str, ...] = ()

    @property
    def identifier(self) -> str:
        return f"OP-{self.number}"

    @property
    def title(self) -> str:
        match = _CRITERION.search(self.text)
        named = str(match.group(1)) if match else self.text
        flat = " ".join(named.split()).rstrip(".")
        return flat if len(flat) <= _MAX_TITLE_CHARS else f"{flat[: _MAX_TITLE_CHARS - 1]}\u2026"

    @property
    def history(self) -> str:
        return " ".join(" ".join((self.text, *self.reports)).split())

    def still_open(self, review: int, evidence: str, *, sent_back: bool) -> OpenPoint:
        report = f"Still open in review {review}: {evidence}"
        return replace(self, sent_back=sent_back, reports=(*self.reports, report)[-_MAX_REPORTS:])
