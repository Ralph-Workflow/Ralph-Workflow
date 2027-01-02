from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, cast

from loguru import logger

from ralph.git.changes_unknown_error import ChangesUnknownError
from ralph.project_policy import markers
from ralph.project_policy.publication import AGENT_STATE_PREFIX

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable

    from ralph.workspace.protocol import Workspace


_ABSENT = "absent"
_UNFINISHED_RECORD = f"{markers.POLICY_REMEDIATION_WRITES_REL_PATH}.tmp"


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def policy_scope_paths(workspace: Workspace) -> list[str]:
    try:
        entries = workspace.list_dir(markers.CANONICAL_DIR.rstrip("/"))
    except (OSError, ValueError):
        entries = []
    paths = [f"{markers.CANONICAL_DIR}{entry.rsplit('/', 1)[-1]}" for entry in entries]
    paths.extend(name for name in (markers.AGENTS_MD, markers.CLAUDE_MD) if workspace.exists(name))
    return sorted(set(paths))


def _read_record(workspace: Workspace) -> dict[str, str]:
    if not workspace.exists(markers.POLICY_REMEDIATION_WRITES_REL_PATH):
        return {}
    try:
        payload: object = json.loads(workspace.read(markers.POLICY_REMEDIATION_WRITES_REL_PATH))
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}
    record = cast("dict[str, object]", payload)
    return {path: digest for path, digest in record.items() if isinstance(digest, str)}


def _current_digest(workspace: Workspace, path: str) -> str | None:
    if not workspace.exists(path):
        return _ABSENT
    try:
        return _digest(workspace.read(path))
    except (OSError, ValueError):
        return None


def without_ralph_authored(workspace: Workspace, pre_run_dirty: frozenset[str]) -> frozenset[str]:
    record = _read_record(workspace)
    if not record:
        return pre_run_dirty
    return frozenset(
        path
        for path in pre_run_dirty
        if path not in record or record[path] != _current_digest(workspace, path)
    )


def with_unrecorded_changes(
    workspace: Workspace,
    user_owned: frozenset[str],
    dirty: frozenset[str],
    *,
    engine_wrote: Collection[str] = (),
) -> frozenset[str]:
    return user_owned | {
        path
        for path in without_ralph_authored(workspace, dirty)
        if path not in engine_wrote and not path.startswith(AGENT_STATE_PREFIX)
    }


def record_remediation_writes(
    workspace: Workspace, user_owned: frozenset[str], dirty: frozenset[str]
) -> None:
    earlier = {
        path: digest
        for path, digest in _read_record(workspace).items()
        if path in dirty and path in user_owned
    }
    written = _digests(
        workspace,
        (path for path in dirty - user_owned if not path.startswith(AGENT_STATE_PREFIX)),
    )
    _write_record(workspace, earlier | written)


def recorded_paths(workspace: Workspace) -> frozenset[str]:
    return frozenset(_read_record(workspace))


def forget_committed_writes(
    workspace: Workspace, dirty: frozenset[str], *, engine_wrote: Collection[str] = ()
) -> None:
    kept = {path: digest for path, digest in _read_record(workspace).items() if path in dirty}
    _write_record(workspace, kept | _digests(workspace, dirty.intersection(engine_wrote)))


def record_writes_when_known(
    workspace: Workspace, user_owned: frozenset[str], ask: Callable[[], frozenset[str]]
) -> None:
    try:
        dirty = ask()
    except ChangesUnknownError as exc:
        logger.debug("what the policy round wrote could not be recorded: {}", exc)
        return
    record_remediation_writes(workspace, user_owned, dirty)


def forget_writes_when_known(
    workspace: Workspace,
    ask: Callable[[], frozenset[str]],
    *,
    engine_wrote: Collection[str] = (),
) -> None:
    try:
        dirty = ask()
    except ChangesUnknownError as exc:
        logger.debug("the record of the policy round stays as it is: {}", exc)
        return
    forget_committed_writes(workspace, dirty, engine_wrote=engine_wrote)


def _digests(workspace: Workspace, paths: Iterable[str]) -> dict[str, str]:
    digests = {path: _current_digest(workspace, path) for path in sorted(paths)}
    return {path: digest for path, digest in digests.items() if digest is not None}


def _write_record(workspace: Workspace, record: dict[str, str]) -> None:
    try:
        workspace.write(_UNFINISHED_RECORD, json.dumps(record, indent=1))
        workspace.move(
            _UNFINISHED_RECORD, markers.POLICY_REMEDIATION_WRITES_REL_PATH, overwrite=True
        )
    except (OSError, ValueError):
        return
