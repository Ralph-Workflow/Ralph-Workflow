from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Final

from ralph.mcp.artifacts.markdown._labelled_fields import labelled_fields
from ralph.project_policy._point_kind import ESCAPE, FALSE_ALARM

_MAX_TITLE_CHARS: Final = 160
_MAX_REPORTS: Final = 5


@dataclass(frozen=True)
class OpenPoint:
    number: int
    text: str
    sent_back: bool = False
    reports: tuple[str, ...] = ()
    kind: str = ""
    real_file: bool = False

    @property
    def constructed(self) -> bool:
        return self.kind == FALSE_ALARM and not self.real_file

    @property
    def label(self) -> str:
        if self.kind != FALSE_ALARM:
            return self.kind.replace("_", " ")
        return f"false alarm, {'project file' if self.real_file else 'constructed input'}"

    @property
    def escaped(self) -> bool:
        return self.kind in {"", ESCAPE}

    @property
    def identifier(self) -> str:
        return f"OP-{self.number}"

    @property
    def title(self) -> str:
        _before, fields = labelled_fields(self.text, ("Criterion:", "Expected observation:"))
        flat = fields.get("Criterion:", " ".join(self.text.split())).rstrip(".")
        return flat if len(flat) <= _MAX_TITLE_CHARS else f"{flat[: _MAX_TITLE_CHARS - 1]}\u2026"

    @property
    def history(self) -> str:
        return " ".join(" ".join((self.text, *self.reports)).split())

    def still_open(self, review: int, evidence: str, *, sent_back: bool) -> OpenPoint:
        report = f"Still open in review {review}: {evidence}"
        return replace(self, sent_back=sent_back, reports=(*self.reports, report)[-_MAX_REPORTS:])
