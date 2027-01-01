from __future__ import annotations

import re
from typing import Final

_STAT_RE: Final = re.compile(r"stat(?!us|e)", re.IGNORECASE)
_WITH_A_RANGE: Final = (
    "For the changed lines per file use git_diff with ref '{range}' and format 'summary'."
)
_CALL_THAT_COUNTS: Final[dict[str, str]] = {
    "git_diff": "For the changed lines per file use format 'summary'.",
    "git_log": _WITH_A_RANGE.format(range="A..B"),
    "git_show": _WITH_A_RANGE.format(range="COMMIT~1..COMMIT")
    + " The first commit has no COMMIT~1.",
    "git_status": "For the changed lines per file use git_diff with format 'summary'.",
}


def stat_advice(tool: str, *asked: object) -> list[str]:
    wanted = any(_STAT_RE.search(str(text)) for text in asked)
    return [_CALL_THAT_COUNTS[tool]] if wanted and tool in _CALL_THAT_COUNTS else []


__all__ = ["stat_advice"]
