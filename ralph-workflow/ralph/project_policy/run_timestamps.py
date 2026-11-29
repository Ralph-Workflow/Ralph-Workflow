from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Callable

_FILE_HEADER: Final[str] = "+++ "

_RUN_TIMESTAMP_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![\w-])\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?(?![\w:]|\.\d)"
)

_RUN_MEASUREMENT_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![\w.])\d+\.\d{2,}\s?(?:ms|s|%)(?![\w])"
)


_GATE_LANE_REVIEW_RE: Final[re.Pattern[str]] = re.compile(
    r"gate-lane review \(\d{4}-\d{2}-\d{2}", re.IGNORECASE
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


def gate_lane_review_entries(text: str) -> int:
    return sum(1 for _ in _GATE_LANE_REVIEW_RE.finditer(text))


def appended_gate_lane_reviews(
    diff: str, existing_entries: Callable[[str], int]
) -> tuple[str, ...]:
    path = ""
    balance: dict[str, int] = {}
    for line in diff.splitlines():
        if line.startswith(_FILE_HEADER):
            target = line[len(_FILE_HEADER) :].strip()
            path = target[2:] if target.startswith("b/") else target
            continue
        if line.startswith(("+++", "---")) or line[:1] not in {"+", "-"}:
            continue
        entries = gate_lane_review_entries(line[1:])
        if entries:
            balance[path] = balance.get(path, 0) + (entries if line[0] == "+" else -entries)
    return tuple(
        f"{entry_path}: {count} more dated gate-lane review entr{'y' if count == 1 else 'ies'}"
        for entry_path, count in balance.items()
        if count > 0 and existing_entries(entry_path) > 0
    )


__all__ = [
    "appended_gate_lane_reviews",
    "gate_lane_review_entries",
    "run_measurements_in_added_lines",
    "run_timestamps_in_added_lines",
]
