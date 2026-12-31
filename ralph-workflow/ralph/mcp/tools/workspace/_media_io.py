from __future__ import annotations

import contextlib
import json
import threading
from collections import OrderedDict
from functools import partial
from itertools import chain
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from ralph._typed_attrs import read_attr
from ralph.checked_accessors import as_object_dict
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND, FileBackend
from ralph.mcp.artifacts.idempotent_write import (
    atomic_write_text_if_changed,
    write_bytes_if_changed,
)
from ralph.mcp.multimodal._resource_link import (
    expired_handle_message,
    is_capture,
    unknown_handle_message,
)
from ralph.mcp.multimodal.resources import ManifestEntry, build_media_uri
from ralph.mcp.tools._cache_retention import files_within, prune_cache_files
from ralph.prompts.debug_dump import (
    media_cache_artifact_path,
    media_registry_path,
    media_session_path,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from typing import Protocol

    from ralph.mcp.tools._cache_retention import CachePruneResult
    from ralph.workspace import Workspace

    class CachePruner(Protocol):
        def __call__(
            self,
            files: Iterable[Path],
            *,
            max_total_bytes: int,
            keep_paths: Iterable[Path] = (),
        ) -> CachePruneResult: ...


_MEDIA_SESSION_SCHEMA_VERSION = "2"
MEDIA_CACHE_MAX_TOTAL_BYTES = 256 * 1024 * 1024

MEDIA_REGISTRY_MAX_ENTRIES = 256

BEFORE_SET = "before-set"

_EXPIRED_IDS_KEPT = 2048

_REGISTRY_LOCK = threading.Lock()


def _media_session_identity(entry: dict[str, str]) -> str:
    identity_key = entry.get("identity_key", "")
    if identity_key:
        return identity_key
    source_uri = entry.get("source_uri", "")
    source_path = entry.get("source_path", "")
    modality = entry.get("modality", "")
    artifact_id = entry.get("artifact_id", "")
    uri = entry.get("uri", "")
    if source_uri:
        return f"source-uri:{modality}:{source_uri}"
    if source_path:
        return f"source-path:{modality}:{source_path}"
    return f"artifact-id:{artifact_id or uri}"


def write_durable_media_cache(
    workspace: Workspace,
    artifact_id: str,
    raw_bytes: bytes,
    *,
    backend: FileBackend = DEFAULT_FILE_BACKEND,
    cache_pruner: CachePruner = prune_cache_files,
) -> str:
    if len(raw_bytes) > MEDIA_CACHE_MAX_TOTAL_BYTES:
        return ""
    cache_path = media_cache_artifact_path(artifact_id)
    try:
        abs_path = Path(workspace.absolute_path(cache_path))
        write_bytes_if_changed(
            backend,
            abs_path,
            raw_bytes,
            prepare_write=lambda: backend.mkdir(abs_path.parent, parents=True, exist_ok=True),
        )
        cache_pruner(
            abs_path.parent.glob("*"),
            max_total_bytes=MEDIA_CACHE_MAX_TOTAL_BYTES,
            keep_paths=chain((abs_path,), _before_set_copies(workspace)),
        )
    except (OSError, RuntimeError, ValueError, KeyError, AttributeError):
        return ""
    return cache_path


def _entry_has_available_cache(workspace: Workspace, entry: dict[str, str]) -> bool:
    cache_path = entry.get("cache_path", "")
    if not cache_path:
        return True
    try:
        return workspace.is_file(cache_path)
    except (OSError, RuntimeError, ValueError, KeyError, AttributeError):
        return False


def _drop_evicted_cache_entries(
    workspace: Workspace,
    artifacts: list[dict[str, str]],
) -> list[dict[str, str]]:
    return [artifact for artifact in artifacts if _entry_has_available_cache(workspace, artifact)]


def _registry_payload(workspace: Workspace) -> dict[str, object]:
    with contextlib.suppress(
        TypeError, OSError, RuntimeError, ValueError, KeyError, AttributeError
    ):
        payload: object = json.loads(workspace.read(media_registry_path()))
        return as_object_dict(payload)
    return {}


def _registry_rows(payload: dict[str, object]) -> list[dict[str, str]]:
    rows = payload.get("artifacts")
    if not isinstance(rows, list):
        return []
    return [
        {str(key): str(value) for key, value in row.items()}
        for row in rows
        if isinstance(row, dict)
    ]


def _expired_ids(payload: dict[str, object]) -> list[str]:
    expired = payload.get("expired")
    return [str(artifact_id) for artifact_id in expired] if isinstance(expired, list) else []


def _within_limits(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    captures = [row for row in rows if is_capture(row.get("identity_key", ""))]
    others = [row for row in rows if not is_capture(row.get("identity_key", ""))]
    before_set = _before_set_rows(captures)
    later = [row for row in captures if row not in before_set]
    room = MEDIA_REGISTRY_MAX_ENTRIES - len(before_set)
    return [*others[-MEDIA_REGISTRY_MAX_ENTRIES:], *before_set, *later[-room:]]


def _before_set_rows(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    before_set = [row for row in rows if row.get("kept_for") == BEFORE_SET]
    return before_set[-(MEDIA_REGISTRY_MAX_ENTRIES // 2) :]


def _before_set_copies(workspace: Workspace) -> Iterator[Path]:
    rows = _before_set_rows(_registry_rows(_registry_payload(workspace)))
    copies = [
        Path(workspace.absolute_path(cache_path))
        for row in rows
        if (cache_path := row.get("cache_path"))
    ]
    yield from files_within(copies, max_total_bytes=MEDIA_CACHE_MAX_TOTAL_BYTES // 2)


def has_media_copy(workspace: Workspace, uri: str) -> bool:
    entry = _load_persisted_registry_entry(workspace, uri.rpartition("/")[2])
    return (
        entry is not None
        and bool(entry.get("cache_path"))
        and _entry_has_available_cache(workspace, entry)
    )


def persist_media_registry_rows(workspace: Workspace, new_rows: list[dict[str, str]]) -> None:
    with (
        contextlib.suppress(TypeError, OSError, RuntimeError, ValueError, KeyError, AttributeError),
        _REGISTRY_LOCK,
    ):
        payload = _registry_payload(workspace)
        old_rows = _registry_rows(payload)
        new_ids = {row["artifact_id"] for row in new_rows}
        if any(row.get("kept_for") == BEFORE_SET for row in new_rows):
            old_rows = [{**row, "kept_for": ""} for row in old_rows]
        rows = [row for row in old_rows if row.get("artifact_id") not in new_ids] + new_rows
        kept = _within_limits(rows)
        kept_ids = {row.get("artifact_id", "") for row in kept}
        expired = [
            *_expired_ids(payload),
            *(row_id for row in rows if (row_id := row.get("artifact_id", "")) not in kept_ids),
        ][-_EXPIRED_IDS_KEPT:]
        new_payload: dict[str, object] = {
            "schema_version": _MEDIA_SESSION_SCHEMA_VERSION,
            "artifacts": kept,
            "expired": expired,
        }
        registry = Path(workspace.absolute_path(media_registry_path()))
        atomic_write_text_if_changed(
            DEFAULT_FILE_BACKEND,
            registry,
            json.dumps(new_payload, indent=2),
            tmp_path=registry.with_name(f".{registry.name}.tmp"),
            prepare_write=lambda: DEFAULT_FILE_BACKEND.mkdir(
                registry.parent, parents=True, exist_ok=True
            ),
        )
        still_named = {row.get("cache_path", "") for row in kept}
        for cache_path in {row.get("cache_path", "") for row in old_rows} - still_named:
            _remove_copy(workspace, cache_path)


def _remove_copy(workspace: Workspace, cache_path: str) -> None:
    if cache_path != media_cache_artifact_path(PurePosixPath(cache_path).name):
        return
    with contextlib.suppress(OSError, ValueError):
        workspace.remove(cache_path)


def missing_handle_message(workspace: Workspace, uri: str, artifact_id: str) -> str:
    if artifact_id in _expired_ids(_registry_payload(workspace)):
        return expired_handle_message(uri, kept=MEDIA_REGISTRY_MAX_ENTRIES)
    return unknown_handle_message(uri)


def _load_persisted_registry_entry(
    workspace: Workspace,
    artifact_id: str,
) -> dict[str, str] | None:
    for row in _registry_rows(_registry_payload(workspace)):
        if row.get("artifact_id") == artifact_id:
            return row
    return None


def _load_artifact_bytes(
    workspace: Workspace,
    cache_path: str,
    source_path: str,
) -> bytes | None:
    if cache_path:
        with contextlib.suppress(OSError, RuntimeError, ValueError, KeyError, AttributeError):
            return DEFAULT_FILE_BACKEND.read_bytes(Path(workspace.absolute_path(cache_path)))
    if source_path:
        with contextlib.suppress(OSError, RuntimeError, ValueError, KeyError, AttributeError):
            return DEFAULT_FILE_BACKEND.read_bytes(Path(workspace.absolute_path(source_path)))
    return None


def persisted_media_entry(workspace: Workspace, artifact_id: str) -> ManifestEntry | None:
    persisted = _load_persisted_registry_entry(workspace, artifact_id)
    if persisted is None:
        return None
    cache_path = persisted.get("cache_path", "")
    source_path = persisted.get("source_path", "")
    return ManifestEntry(
        artifact_id=artifact_id,
        identity_key=persisted.get("identity_key", ""),
        uri=build_media_uri(artifact_id),
        mime_type=persisted.get("mime_type", "application/octet-stream"),
        title=persisted.get("title", ""),
        modality=persisted.get("modality", "file"),
        cache_path=cache_path,
        source_path=source_path,
        _byte_loader=partial(_load_artifact_bytes, workspace, cache_path, source_path),
    )


def _persist_media_session_entry(
    session: object,
    workspace: Workspace,
    meta: dict[str, str],
) -> None:
    drain: object = read_attr(session, "drain", None)
    phase = str(drain) if drain else "standalone"
    path = media_session_path(phase)
    uri = meta["uri"]
    artifact_id = uri.rsplit("/", maxsplit=1)[-1]
    new_entry: dict[str, str] = {
        "artifact_id": artifact_id,
        "uri": uri,
        "mime_type": meta["mime_type"],
        "title": meta["title"],
        "modality": meta["modality"],
        "delivery": meta.get("delivery", "resource_reference_replay"),
        "reason": meta["reason"],
        "source_path": meta.get("source_path", ""),
        "cache_path": meta.get("cache_path", ""),
        "source_uri": meta.get("source_uri", ""),
        "block_type": meta.get("block_type", ""),
        "failure_kind": meta.get("failure_kind", ""),
        "identity_key": meta.get("identity_key", ""),
    }
    with contextlib.suppress(
        TypeError, OSError, RuntimeError, ValueError, KeyError, AttributeError
    ):
        try:
            data: dict[str, object] = json.loads(workspace.read(path))
            raw_artifacts = data.get("artifacts", [])
            artifacts: list[dict[str, str]] = (
                list(raw_artifacts) if isinstance(raw_artifacts, list) else []
            )
        except (
            TypeError,
            OSError,
            RuntimeError,
            ValueError,
            KeyError,
            AttributeError,
            json.JSONDecodeError,
        ):
            artifacts = []
        artifacts = _drop_evicted_cache_entries(workspace, artifacts)

        new_identity = _media_session_identity(new_entry)
        ordered: OrderedDict[str, dict[str, str]] = OrderedDict()
        for artifact in artifacts:
            normalized = {str(k): str(v) for k, v in artifact.items()}
            ordered[_media_session_identity(normalized)] = normalized
        ordered[new_identity] = new_entry
        payload: dict[str, object] = {
            "schema_version": _MEDIA_SESSION_SCHEMA_VERSION,
            "phase": phase,
            "artifacts": list(ordered.values())[-MEDIA_REGISTRY_MAX_ENTRIES:],
        }
        workspace.write(path, json.dumps(payload, indent=2))
    persist_media_registry_rows(workspace, [new_entry])
