from __future__ import annotations

import difflib
import functools
import re
from typing import Final

from ralph.project_policy import markers
from ralph.project_policy._findings import PolicyFinding

_PATH_CHARS: Final[str] = r"[^\s`'\"(),;:]"

_LOCAL_DIR_PATH: Final[str] = rf"(?:tmp|\.agent)/{_PATH_CHARS}+"

_LEDGER_FILE_PATH: Final[str] = (
    rf"(?!(?:tests?|spec)/)(?!{_PATH_CHARS}*/fixtures/)"
    rf"{_PATH_CHARS}+\.(?:ndjson|jsonl|log)"
)

_LINE_CITATION_RE: Final[re.Pattern[str]] = re.compile(
    rf"(?<![\w/.:-])`?(?P<path>{_LOCAL_DIR_PATH}|{_LEDGER_FILE_PATH})`?"
    r"(?::\s*|#L)(?P<line>\d+)\b"
)

_RUN_RECEIPT_RE: Final[re.Pattern[str]] = re.compile(
    rf"(?<![\w/.:-])`?(?P<path>(?:tmp|\.agent)/(?!\|){_PATH_CHARS}*"
    r"(?:\d{8}T\d{4,}|\d{6,}|[0-9a-f]{12,})"
    rf"{_PATH_CHARS}*|\.agent/(?!\|){_PATH_CHARS}+\.(?:ndjson|jsonl|log))`?"
)

_VOLATILE_RECORD_RE: Final[re.Pattern[str]] = re.compile(
    rf"(?<![\w/.:-])`?(?:{_LOCAL_DIR_PATH}|{_PATH_CHARS}+\.(?:ndjson|jsonl))`?"
)

_RECORD_COUNT_RE: Final[re.Pattern[str]] = re.compile(
    r"\b\d[\d,]*\s+(?:[\w-]+\s+){0,3}(?:rows?|lines?|entries|records)\b"
)

_SHOWN_CITATIONS: Final[int] = 3

_REQUIRED_OUTCOME: Final[str] = (
    "replace every citation of worktree-local or append-only evidence (a line, row count, "
    "excerpt, or per-run receipt under `tmp/` or `.agent/`, or in an `*.ndjson`/`*.jsonl`/"
    "`*.log` ledger) with durable text: name the stage or profile and record its last run "
    "as a calendar date with a durable source (a CI run id, a committed baseline, or the "
    "gate-lane review entry), and derive any verdict from the local ledger at run time "
    "instead of committing it. Those records differ in every checkout and go stale on the "
    "next run, so never re-point or recount a citation; a check whose oracle compares "
    "committed text with a worktree-local record tests no product behaviour and is replaced "
    "by the run-time derivation (Ralph's bundled verification starter, High-churn evidence); "
    "if a project check fails once the citations are gone, change that check, never restore "
    "the citations or revert this file to make the gate pass"
)


_VOLATILE_TOKENS: Final[tuple[str, ...]] = ("tmp/", ".agent/", ".ndjson", ".jsonl", ".log")

_RECORD_TOKENS: Final[tuple[str, ...]] = ("tmp/", ".agent/", ".ndjson", ".jsonl")


def _citations(content: str) -> list[str]:
    return list(_cached_citations(content))


def _cached_citations_uncached(content: str) -> tuple[str, ...]:
    if not any(token in content for token in _VOLATILE_TOKENS):
        return ()
    spans: list[tuple[int, int, str]] = []
    for pattern in (_LINE_CITATION_RE, _RUN_RECEIPT_RE):
        for match in pattern.finditer(content):
            if any(start <= match.start() < end for start, end, _ in spans):
                continue
            spans.append((match.start(), match.end(), match.group(0).strip("`")))
    for line in content.splitlines():
        if not any(token in line for token in _RECORD_TOKENS):
            continue
        record = _VOLATILE_RECORD_RE.search(line)
        count = _RECORD_COUNT_RE.search(line)
        if record is None or count is None:
            continue
        if any(record.group(0).strip("`") == text for _, _, text in spans):
            continue
        spans.append(
            (len(content), len(content), f"{count.group(0)} of {record.group(0).strip('`')}")
        )
    return tuple(text for _, _, text in sorted(spans))


_cached_citations = functools.lru_cache(maxsize=256)(_cached_citations_uncached)


def check_volatile_evidence_citations(
    content: str, path: str, filename: str
) -> list[PolicyFinding]:
    citations = _citations(content)
    if not citations:
        return []
    shown = ", ".join(citations[:_SHOWN_CITATIONS])
    more = len(citations) - _SHOWN_CITATIONS
    suffix = f", and {more} more" if more > 0 else ""
    return [
        PolicyFinding(
            requirement_id=f"{markers.ID_VOLATILE_EVIDENCE}:{filename}",
            path=path,
            missing_evidence=(
                f"{len(citations)} citation(s) into worktree-local or append-only evidence"
            ),
            required_outcome=f"{_REQUIRED_OUTCOME}; cited here: {shown}{suffix}",
        )
    ]


_MAX_REPORTED_DIFF_CITATIONS: Final[int] = 20


def volatile_citations_in_added_lines(diff_text: str) -> list[str]:
    found: list[str] = []
    current_file = ""
    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            target = line[4:].strip()
            current_file = target[2:] if target.startswith("b/") else target
            continue
        if not line.startswith("+") or not current_file or current_file == "/dev/null":
            continue
        found.extend(f"{current_file}: {citation}" for citation in _citations(line[1:]))
        if len(found) >= _MAX_REPORTED_DIFF_CITATIONS:
            return found[:_MAX_REPORTED_DIFF_CITATIONS]
    return found


_TEST_DIRS: Final[frozenset[str]] = frozenset({"test", "tests", "spec", "__tests__"})
_TEST_NAME_RE: Final[re.Pattern[str]] = re.compile(
    r"(^test_.*|.*_test\.[^.]+$|.*_spec\.[^.]+$|.*\.test\.[^.]+$|.*\.spec\.[^.]+$)"
)


def _is_test_path(path: str) -> bool:
    parts = path.split("/")
    return bool(_TEST_DIRS.intersection(parts[:-1])) or bool(_TEST_NAME_RE.match(parts[-1]))


def check_added_volatile_citations(diff_text: str) -> list[PolicyFinding]:
    by_file: dict[str, list[str]] = {}
    for entry in volatile_citations_in_added_lines(diff_text):
        path, _sep, citation = entry.partition(": ")
        if path.startswith(markers.CANONICAL_DIR) or _is_test_path(path):
            continue
        by_file.setdefault(path, []).append(citation)
    return [
        PolicyFinding(
            requirement_id=f"{markers.ID_VOLATILE_EVIDENCE}:{path}",
            path=path,
            missing_evidence=(
                f"the uncommitted change adds {len(citations)} citation(s) of worktree-local "
                "or append-only evidence"
            ),
            required_outcome=(
                f"{_REQUIRED_OUTCOME}; added here: {', '.join(citations[:_SHOWN_CITATIONS])}. "
                "If a check demands such a citation, change the check to derive it at run time"
            ),
        )
        for path, citations in sorted(by_file.items())
    ]


_MEASUREMENT_FACT_RE: Final[re.Pattern[str]] = re.compile(
    r"^RALPH-FACT:\s*(?P<key>(?:[a-z0-9]+_)*(?:budget|cost_floor|overage)s?(?:_[a-z0-9]+)*)\s*:"
)


_RUN_MEASUREMENT_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![\w.])\d+(?:\.\d+)?\s?(?:ms|s|%)(?![\w])"
)

_SAME_LINE_RATIO: Final[float] = 0.6
_PENDING_VALUE: Final[str] = "RALPH-PENDING"


def _run_measurements(line: str) -> list[str]:
    return sorted(match.group(0).replace(" ", "") for match in _RUN_MEASUREMENT_RE.finditer(line))


def _is_measurement_refresh(old: str, new: str) -> bool:
    if measurement_fact_key(old) is not None or measurement_fact_key(new) is not None:
        return False
    old_figures, new_figures = _run_measurements(old), _run_measurements(new)
    if not old_figures or not new_figures or old_figures == new_figures:
        return False
    ratio = difflib.SequenceMatcher(a=old.split(), b=new.split(), autojunk=False).ratio()
    return ratio >= _SAME_LINE_RATIO


def refreshed_measurement_lines(diff_text: str) -> list[tuple[str, str, str]]:
    refreshed: list[tuple[str, str, str]] = []
    current_file = ""
    removed: list[str] = []
    added: list[str] = []

    def flush() -> None:
        if current_file.startswith(markers.CANONICAL_DIR):
            refreshed.extend(
                (current_file, old, new)
                for old, new in zip(removed, added, strict=False)
                if _is_measurement_refresh(old, new)
            )
        removed.clear()
        added.clear()

    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            flush()
            target = line[4:].strip()
            current_file = target[2:] if target.startswith("b/") else target
        elif line.startswith(("--- ", "diff ", "@@")):
            flush()
        elif line.startswith("-"):
            removed.append(line[1:])
        elif line.startswith("+"):
            added.append(line[1:])
    flush()
    return refreshed


def measurement_fact_key(line: str) -> str | None:
    match = _MEASUREMENT_FACT_RE.match(line.strip())
    return match.group("key") if match else None


def refreshed_measurement_facts(diff_text: str) -> list[str]:
    removed: dict[tuple[str, str], list[str | None]] = {}
    added: dict[tuple[str, str], list[str | None]] = {}
    current_file = ""
    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            target = line[4:].strip()
            current_file = target[2:] if target.startswith("b/") else target
            continue
        if line.startswith(("---", "+++")) or not current_file:
            continue
        sign, body = line[:1], line[1:].strip()
        match = _MEASUREMENT_FACT_RE.match(body)
        if match is None or sign not in {"+", "-"}:
            continue
        lines = added if sign == "+" else removed
        lines.setdefault((current_file, match.group("key")), []).append(
            _digits_if_pending(body[match.end() :])
        )
    return [
        f"{path}: {key}"
        for (path, key), now in sorted(added.items())
        if (path, key) in removed and (None in now or now != removed[path, key])
    ]


def _digits_if_pending(value: str) -> str | None:
    if not value.strip().startswith(_PENDING_VALUE):
        return None
    return "".join(char for char in value if char.isnumeric())
