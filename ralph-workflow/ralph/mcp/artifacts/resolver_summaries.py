from __future__ import annotations

import contextlib
import json
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.checked_accessors import as_str_list, loads_json
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed

if TYPE_CHECKING:
    from pathlib import Path

_RECORD: Final = ".agent/tmp/conflict_resolver_summaries.json"


def _declared(root: Path) -> list[str]:
    try:
        return as_str_list(loads_json((root / _RECORD).read_text(encoding="utf-8")))
    except FileNotFoundError:
        return []
    except (OSError, TypeError, ValueError) as exc:
        logger.warning("The summaries of the conflict resolver could not be read: {}", exc)
        return []


def keep_resolver_summary(root: Path, summary: str) -> None:
    path = root / _RECORD
    summaries = _declared(root)
    summaries.append(summary)
    try:
        DEFAULT_FILE_BACKEND.mkdir(path.parent, parents=True, exist_ok=True)
        write_text_if_changed(DEFAULT_FILE_BACKEND, path, json.dumps(summaries), encoding="utf-8")
    except OSError as exc:
        logger.warning("The summary of the conflict resolver could not be kept: {}", exc)


def take_resolver_summaries(root: Path) -> list[str]:
    path = root / _RECORD
    if not path.exists():
        return []
    declared = _declared(root)
    with contextlib.suppress(OSError):
        path.unlink()
    return declared


__all__ = ["keep_resolver_summary", "take_resolver_summaries"]
