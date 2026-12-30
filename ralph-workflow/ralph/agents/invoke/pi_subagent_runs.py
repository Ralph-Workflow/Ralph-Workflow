from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from ralph.checked_accessors import as_object_dict, loads_json

if TYPE_CHECKING:
    from collections.abc import Callable

_REPORTS_DIR: Final = "subagent-artifacts"
_RECORD_SUFFIX: Final = "_meta.json"
_SHOWN_ID_CHARS: Final = 8


@dataclass(frozen=True)
class PiSubagentRuns:
    reports_dir: str
    finished: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()
    unfinished: tuple[str, ...] = ()


def default_pi_sessions_dir(env_getter: Callable[[str], str | None] = os.environ.get) -> Path:
    agent_dir = env_getter("PI_CODING_AGENT_DIR")
    return (Path(agent_dir) if agent_dir else Path.home() / ".pi" / "agent") / "sessions"


def _record(path: Path) -> dict[str, object]:
    try:
        return as_object_dict(loads_json(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return {}


def read_pi_subagent_runs(sessions_dir: Path, lead_session_id: str) -> PiSubagentRuns | None:
    try:
        lead = next(sessions_dir.glob(f"*/*_{lead_session_id}.jsonl"), None)
        if lead is None:
            return None
        reports_dir = lead.parent / _REPORTS_DIR
        records = sorted(reports_dir.glob(f"*{_RECORD_SUFFIX}"))
        lead_dir = lead.with_suffix("")
        started = sorted(run.name for run in lead_dir.iterdir()) if lead_dir.is_dir() else []
    except OSError:
        return None
    finished: list[str] = []
    failed: list[str] = []
    ended: set[str] = set()
    for path in records:
        record = _record(path)
        if record.get("parentSessionId") != lead_session_id:
            continue
        run_id = str(record.get("runId"))
        ended.add(run_id)
        title = f"{record.get('agent')} {run_id[:_SHOWN_ID_CHARS]}"
        (finished if record.get("exitCode") == 0 else failed).append(title)
    unfinished = [run_id[:_SHOWN_ID_CHARS] for run_id in started if run_id not in ended]
    if not (finished or failed or unfinished):
        return None
    return PiSubagentRuns(
        reports_dir=str(reports_dir),
        finished=tuple(finished),
        failed=tuple(failed),
        unfinished=tuple(unfinished),
    )


__all__ = ["PiSubagentRuns", "default_pi_sessions_dir", "read_pi_subagent_runs"]
