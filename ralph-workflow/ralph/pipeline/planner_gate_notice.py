from __future__ import annotations

import json
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.checked_accessors import as_object_dict, as_str, loads_json
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed
from ralph.prompts.prompt_digest import current_prompt_digest

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.project_policy.verify_command import GateNotice

__all__ = ["notice_given_to_planner", "remember_planner_notice"]

_RECORD: Final = ".agent/tmp/planner_gate_notice.json"


def remember_planner_notice(root: Path, notice: GateNotice | None) -> None:
    path = root / _RECORD
    try:
        path.unlink(missing_ok=True)
        if notice is None:
            return
        kept: dict[str, str] = {
            "request": current_prompt_digest(root) or "",
            "review": notice.for_reviewer,
        }
        write_text_if_changed(
            DEFAULT_FILE_BACKEND,
            path,
            json.dumps(kept),
            encoding="utf-8",
            prepare_write=lambda: path.parent.mkdir(parents=True, exist_ok=True),
        )
    except OSError as exc:
        logger.warning("The planner's verify notice could not be kept for the review: {}", exc)


def notice_given_to_planner(root: Path) -> str:
    try:
        fields: dict[str, object] = as_object_dict(
            loads_json((root / _RECORD).read_text(encoding="utf-8"))
        )
        same_request = as_str(fields["request"]) == (current_prompt_digest(root) or "")
        return as_str(fields["review"]) if same_request else ""
    except FileNotFoundError:
        return ""
    except (OSError, ValueError, TypeError, KeyError) as exc:
        logger.warning("The notice the planner got could not be read for the review: {}", exc)
        return ""
