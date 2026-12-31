from __future__ import annotations

import json
from contextlib import suppress
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from ralph.checked_accessors import as_object_dict, loads_json

if TYPE_CHECKING:
    from ralph.workspace import Workspace


def artifact_fingerprint(absolute_path: Path) -> list[int] | None:
    try:
        st = absolute_path.stat()
    except OSError:
        return None
    return [st.st_mtime_ns, st.st_size]


def _baseline_path(phase: str) -> str:
    return f".agent/tmp/artifact_baseline_{phase}.json"


def record_invocation_baseline(workspace: Workspace, phase: str, artifact_path: str) -> None:
    with suppress(Exception):
        fingerprint = artifact_fingerprint(Path(workspace.absolute_path(artifact_path)))
        payload: dict[str, object] = {"path": artifact_path, "fingerprint": fingerprint}
        workspace.write(_baseline_path(phase), json.dumps(payload))


def record_accepted_submission(
    workspace: Workspace, phase: str, artifact_path: str, digest: str
) -> None:
    baseline_file = _baseline_path(phase)
    with suppress(OSError, RuntimeError, ValueError, TypeError):
        if not workspace.exists(baseline_file):
            return
        payload: dict[str, object] = as_object_dict(loads_json(workspace.read(baseline_file)))
        if payload.get("path") == artifact_path:
            payload["accepted"] = digest
            workspace.write(baseline_file, json.dumps(payload))


def holds_submission(absolute_path: Path, digest: str) -> bool:
    try:
        return sha256(absolute_path.read_bytes()).hexdigest() == digest
    except OSError:
        return False


def is_stale_since_invocation(workspace: Workspace, phase: str, artifact_path: str) -> bool:
    try:
        baseline_file = _baseline_path(phase)
        if not workspace.exists(baseline_file):
            return False
        loaded = loads_json(workspace.read(baseline_file))
        if not isinstance(loaded, dict):
            return False
        payload = as_object_dict(loaded)
        recorded_path = payload.get("path")
        before = payload.get("fingerprint") if recorded_path == artifact_path else None
        written = Path(workspace.absolute_path(artifact_path))
        if before is None or before != artifact_fingerprint(written):
            return False
        accepted = payload.get("accepted")
        return not (isinstance(accepted, str) and holds_submission(written, accepted))
    except (OSError, RuntimeError, ValueError, KeyError):
        return False


def stale_artifact_detail(artifact_path: str, artifact_type: str) -> str:
    return (
        f"The agent did not submit a new {artifact_type}: {artifact_path} is unchanged "
        "from before this run, so it is a leftover from an earlier iteration. "
        f"Submit the {artifact_type} before declaring completion."
    )
