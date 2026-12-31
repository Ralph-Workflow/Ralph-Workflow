from __future__ import annotations

import json
from collections import Counter
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.checked_accessors import as_object_dict, as_str, loads_json
from ralph.git.git_call_policy import GIT_CALL_FAILURES
from ralph.git.subprocess_runner import run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from ralph.pipeline.conflict_resolution.declared_deletions import DeclaredDeletions
    from ralph.pipeline.conflict_resolution.deletion_entry import DeletionEntry

_RECORD: Final[str] = ".agent/tmp/accepted_conflict_deletions.json"
_NOT_SHOWN: Final[str] = "not shown yet"
_SHOWN: Final[str] = "shown to an analysis"
_MAX_LISTED: Final[int] = 20
_MAX_REASON_CHARS: Final[int] = 300


def _lines(text: str) -> Counter[str]:
    return Counter(line.strip() for line in text.splitlines() if line.strip())


def _blob(root: Path, blob: str | None) -> Counter[str]:
    if blob is None:
        return Counter()
    result = run_git(("cat-file", "blob", blob), cwd=root, label="git-deleted-conflict-version")
    if result.returncode != 0:
        raise OSError(f"version {blob} could not be read")
    return _lines(result.stdout)


def _side(root: Path, blobs: Mapping[int, str], side: int, name: str, now_in: Sequence[str]) -> str:
    try:
        added = _blob(root, blobs[side]) - _blob(root, blobs.get(1))
        kept: Counter[str] = Counter()
        for path in now_in:
            kept += _lines((root / path).read_text(encoding="utf-8", errors="replace"))
    except GIT_CALL_FAILURES as exc:
        counted = f"its lines could not be counted ({exc})"
    else:
        counted = (
            f"lines it had added: {added.total()}, of these not found there word for word: "
            f"{(added - kept).total()}"
        )
    where = ", ".join(f"`{path}`" for path in now_in) or "nowhere"
    return f"{name} (`{blobs[side]}`): now in {where}; {counted}"


def remember_accepted_deletions(
    declared: DeclaredDeletions, accepted: Mapping[str, DeletionEntry], names: Mapping[int, str]
) -> tuple[str, ...]:
    root = declared.root
    told = {
        path: "; ".join(
            (
                *(
                    _side(root, declared.blobs[path], side, names[side], now_in)
                    for side, now_in in entry.now_in.items()
                ),
                f"reason given: {json.dumps(entry.reason[:_MAX_REASON_CHARS], ensure_ascii=False)}",
            )
        )
        for path, entry in accepted.items()
    }
    earlier = [item for item in _kept(root) if item["path"] not in told]
    added = [{"path": path, "text": text, "state": _NOT_SHOWN} for path, text in told.items()]
    _keep(root, [*earlier, *added])
    return tuple(f"`{path}` was deleted by the resolver; {text}" for path, text in told.items())


def _items(listed: object) -> list[dict[str, str]]:
    if not isinstance(listed, list):
        raise TypeError("the record is not a list")
    items = [as_object_dict(item) for item in listed]
    return [{key: as_str(item[key]) for key in ("path", "text", "state")} for item in items]


def _kept(root: Path) -> list[dict[str, str]]:
    try:
        return _items(loads_json((root / _RECORD).read_text(encoding="utf-8")))
    except FileNotFoundError:
        return []
    except (OSError, KeyError, TypeError, ValueError) as exc:
        logger.warning("The accepted conflict deletions could not be read: {}", exc)
        return []


def _keep(root: Path, items: Sequence[Mapping[str, str]]) -> None:
    path = root / _RECORD
    try:
        DEFAULT_FILE_BACKEND.mkdir(path.parent, parents=True, exist_ok=True)
        write_text_if_changed(DEFAULT_FILE_BACKEND, path, json.dumps(items))
    except OSError as exc:
        logger.warning("The accepted conflict deletions could not be kept: {}", exc)


def forget_analyzed_deletions(root: Path) -> None:
    items = _kept(root)
    if items:
        _keep(root, [item for item in items if item["state"] != _SHOWN])


def accepted_deletions_notice(root: Path) -> str:
    items = _kept(root)
    if not items:
        return ""
    current = [{**item, "state": _SHOWN} for item in items if not (root / item["path"]).exists()]
    _keep(root, current)
    if not current:
        return ""
    listed = "\n".join(f"- `{item['path']}`: {item['text']}" for item in current[-_MAX_LISTED:])
    if len(current) > _MAX_LISTED:
        listed += f"\n- and {len(current) - _MAX_LISTED} more, listed in `{_RECORD}`"
    return (
        "## FILES DELETED WHILE RESOLVING A CONFLICT\n\n"
        "Both sides had a version of these files, and an agent deleted them while it resolved a "
        "conflict. Ralph Workflow accepted that on the agent's word and did not check the reason. "
        "Read the two versions by their ids and say whether behaviour or tests got lost. Lines "
        "that are not found word for word may only have been rewritten.\n\n"
        f"{listed}"
    )


__all__ = [
    "accepted_deletions_notice",
    "forget_analyzed_deletions",
    "remember_accepted_deletions",
]
