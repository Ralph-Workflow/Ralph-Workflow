from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.checked_accessors import as_object_dict, as_object_list, as_str, loads_json
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from pathlib import Path

ACCEPTED: Final = "accepted"
POSTPONED: Final = "postponed"
REFUSED: Final = "refused"
NOT_RESOLVED: Final = "not_resolved"
_RECORD: Final = ".agent/conflict_resolver_summaries.json"


@dataclass(frozen=True)
class ResolverSummary:
    text: str
    outcome: str


def each_text_once(summaries: Iterable[ResolverSummary]) -> tuple[ResolverSummary, ...]:
    latest: dict[str, ResolverSummary] = {}
    for summary in summaries:
        latest.pop(summary.text, None)
        latest[summary.text] = summary
    return tuple(latest.values())


def summary_fields(summaries: Iterable[ResolverSummary]) -> list[dict[str, str]]:
    return [{"text": summary.text, "outcome": summary.outcome} for summary in summaries]


def parsed_summaries(value: object) -> tuple[ResolverSummary, ...]:
    listed = [as_object_dict(item) for item in as_object_list(value)]
    return tuple(ResolverSummary(as_str(item["text"]), as_str(item["outcome"])) for item in listed)


def resolver_summaries(root: Path) -> tuple[ResolverSummary, ...]:
    try:
        return parsed_summaries(loads_json((root / _RECORD).read_text(encoding="utf-8")))
    except FileNotFoundError:
        return ()
    except (OSError, KeyError, TypeError, ValueError) as exc:
        logger.warning("The summaries of the conflict resolver could not be read: {}", exc)
        return ()


def _write(root: Path, summaries: Sequence[ResolverSummary]) -> None:
    path = root / _RECORD
    text = json.dumps(summary_fields(summaries))
    try:
        DEFAULT_FILE_BACKEND.mkdir(path.parent, parents=True, exist_ok=True)
        write_text_if_changed(DEFAULT_FILE_BACKEND, path, text, encoding="utf-8")
    except OSError as exc:
        logger.warning("The summary of the conflict resolver could not be kept: {}", exc)


def keep_resolver_summary(root: Path, summary: ResolverSummary) -> None:
    _write(root, each_text_once((*resolver_summaries(root), summary)))


def note_unresolved_round(root: Path) -> None:
    summaries = resolver_summaries(root)
    if any(summary.outcome == ACCEPTED for summary in summaries):
        _write(
            root,
            [
                replace(summary, outcome=NOT_RESOLVED) if summary.outcome == ACCEPTED else summary
                for summary in summaries
            ],
        )


def forget_resolver_summaries(root: Path) -> None:
    path = root / _RECORD
    if path.exists():
        with contextlib.suppress(OSError):
            path.unlink()


__all__ = [
    "ACCEPTED",
    "NOT_RESOLVED",
    "POSTPONED",
    "REFUSED",
    "ResolverSummary",
    "each_text_once",
    "forget_resolver_summaries",
    "keep_resolver_summary",
    "note_unresolved_round",
    "parsed_summaries",
    "resolver_summaries",
    "summary_fields",
]
