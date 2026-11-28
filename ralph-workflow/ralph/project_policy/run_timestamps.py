from __future__ import annotations

import re
from typing import Final

_FILE_HEADER: Final[str] = "+++ "

_RUN_TIMESTAMP_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![\w-])\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?(?![\w:.])"
)

_RUN_MEASUREMENT_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![\w.])\d+\.\d{2,}\s?(?:ms|s|%)(?![\w])"
)


def _introduced(diff: str, pattern: re.Pattern[str], kind: str) -> tuple[str, ...]:
    path = ""
    removed: set[tuple[str, str]] = set()
    added: list[tuple[str, str]] = []
    for line in diff.splitlines():
        if line.startswith(_FILE_HEADER):
            target = line[len(_FILE_HEADER) :].strip()
            path = target[2:] if target.startswith("b/") else target
            continue
        if line.startswith(("+++", "---")) or line[:1] not in {"+", "-"}:
            continue
        found = ((path, match.group(0)) for match in pattern.finditer(line[1:]))
        if line.startswith("-"):
            removed.update(found)
        else:
            added.extend(found)
    findings: list[str] = []
    for entry_path, text in added:
        finding = f"{entry_path}: {kind} {text}"
        if (entry_path, text) not in removed and finding not in findings:
            findings.append(finding)
    return tuple(findings)


def run_timestamps_in_added_lines(diff: str) -> tuple[str, ...]:
    return _introduced(diff, _RUN_TIMESTAMP_RE, "run timestamp")


def run_measurements_in_added_lines(diff: str) -> tuple[str, ...]:
    return _introduced(diff, _RUN_MEASUREMENT_RE, "run measurement")


__all__ = ["run_measurements_in_added_lines", "run_timestamps_in_added_lines"]
