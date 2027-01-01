from __future__ import annotations

import re
from dataclasses import dataclass
from itertools import zip_longest
from typing import TYPE_CHECKING, Final

from ralph.pipeline.gate_failure_lines import CORRECTNESS_FAILURE, digest_of_failures
from ralph.pipeline.gate_listed_names import lists_a_name
from ralph.pipeline.gate_time_limit import ends_a_step, group_at_its_limit

if TYPE_CHECKING:
    from collections.abc import Sequence

_READ_CHARS: Final[int] = 1000
_SHOWN_CHARS: Final[int] = 160
_SHOWN_GROUPS: Final[int] = 10
_STOPPED = re.compile(r"^\s*(?:SIG(?:TERM|KILL)|SignalException)\b")
_EXCEPTION = re.compile(r"\b\w*(?:Error|Exception)(?::|\)\s*$)|\((?:\w+::)+[A-Z]\w*\)\s*$")
_COUNTED = re.compile(r"\b[1-9]\d* (?:failed|failures?)\b")


_WHAT_TO_READ_FIRST: Final[str] = (
    "Failures reported after a stop signal may only be a consequence of it, unless the test tool "
    "reports earlier failures only at the end. This summary cannot tell whether something failed "
    "before the signal, and a group's count covers both. So first read what each group named here "
    "printed before its stop signal and fix real failures there; then look at its running time."
)


@dataclass
class _Group:
    stopped: bool = False
    counted: str = ""
    first_after: str = ""

    def read(self, line: str) -> None:
        if _STOPPED.search(line):
            self.stopped = True
        elif self.stopped and _COUNTED.search(line):
            self.counted = self.counted or line.strip()[:_SHOWN_CHARS]
        elif self.stopped and (CORRECTNESS_FAILURE.search(line) or _EXCEPTION.search(line)):
            self.first_after = self.first_after or line.strip()[:_SHOWN_CHARS]

    def hint(self, name: str, seconds: float) -> str:
        if not (self.counted or self.first_after):
            return ""
        after = f" First failure after the stop signal: `{self.first_after}`."
        count = f" Count of the whole group: `{self.counted}`."
        return (
            f"Group {name} was stopped at its time limit ({seconds:g} s)."
            f"{after if self.first_after else ''}{count if self.counted else ''}"
        )


def fallout_hints(lines: Sequence[str]) -> list[str]:
    if not any("SIG" in line or "SignalException" in line for line in lines):
        return []
    hints: list[str] = []
    group = _Group()
    shortened = [line[:_READ_CHARS] for line in lines]
    for line, following in zip_longest(shortened, shortened[1:], fillvalue=""):
        limit = group_at_its_limit(line)
        if limit is not None and group.stopped:
            hints.append(group.hint(*limit))
            group = _Group()
        elif ends_a_step(line):
            group = _Group()
        elif limit is None and not lists_a_name(line, following):
            group.read(line)
    shown = [hint for hint in hints if hint][:_SHOWN_GROUPS]
    return [*shown, _WHAT_TO_READ_FIRST] if shown else []


def digest_with_fallout(report: list[str]) -> str:
    digest = digest_of_failures(report)
    return "\n".join((*fallout_hints(report), digest)) if digest else ""


__all__ = ["digest_with_fallout", "fallout_hints"]
