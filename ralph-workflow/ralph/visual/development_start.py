from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from ralph.checked_accessors import as_bool, as_object_dict, loads_json
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import atomic_write_text_if_changed

if TYPE_CHECKING:
    from pathlib import Path

DEVELOPMENT_START_PATH: Final = ".agent/development_start.json"


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError(f"expected a string, got {type(value).__name__}")
    return value


def _new_set_id() -> str:
    return f"before-{uuid.uuid4().hex}"


@dataclass(frozen=True)
class DevelopmentStart:
    plan: str
    commit: str
    gap: str
    finished: bool = False
    capturing: bool = False
    set_id: str = field(default_factory=_new_set_id)


def load_development_start(workspace_root: Path) -> DevelopmentStart | None:
    try:
        text = (workspace_root / DEVELOPMENT_START_PATH).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ValueError(f"{DEVELOPMENT_START_PATH} cannot be read: {exc}") from exc
    try:
        fields = as_object_dict(loads_json(text))
        return DevelopmentStart(
            plan=_text(fields["plan"]),
            commit=_text(fields["commit"]),
            gap=_text(fields["gap"]),
            finished=as_bool(fields["finished"]),
            capturing=as_bool(fields.get("capturing", False)),
            set_id=_text(fields["set_id"]),
        )
    except (TypeError, KeyError) as exc:
        raise ValueError(f"{DEVELOPMENT_START_PATH} is damaged: {exc}") from exc


def save_development_start(workspace_root: Path, start: DevelopmentStart) -> None:
    path = workspace_root / DEVELOPMENT_START_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    fields: dict[str, object] = {
        "plan": start.plan,
        "commit": start.commit,
        "gap": start.gap,
        "finished": start.finished,
        "capturing": start.capturing,
        "set_id": start.set_id,
    }
    atomic_write_text_if_changed(
        DEFAULT_FILE_BACKEND,
        path,
        json.dumps(fields, sort_keys=True),
        tmp_path=path.with_suffix(".tmp"),
        encoding="utf-8",
    )


__all__ = [
    "DEVELOPMENT_START_PATH",
    "DevelopmentStart",
    "load_development_start",
    "save_development_start",
]
