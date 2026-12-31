from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable

from ralph._typed_attrs import read_attr
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed
from ralph.mcp.tools._shown_diagnostics import shown_diagnostics
from ralph.mcp.tools.artifact import (
    DEFAULT_ARTIFACT_HANDLER_DEPS,
    ArtifactHandlerDeps,
    _session_drain,
    _workspace_root,
)

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.mcp.artifacts.markdown import Diagnostic
    from ralph.mcp.tools.coordination import CoordinationSessionLike, WorkspaceLike


@runtime_checkable
class _WorkerNamespaceSession(Protocol):
    worker_namespace: Path | None


@runtime_checkable
class _WorkerArtifactDirSession(Protocol):
    worker_artifact_dir: Path | None


@runtime_checkable
class _PhaseScopedSession(Protocol):
    phase: str


def _worker_namespace(session: object) -> Path | None:
    if isinstance(session, _WorkerNamespaceSession) and session.worker_namespace is not None:
        return session.worker_namespace
    if isinstance(session, _WorkerArtifactDirSession) and session.worker_artifact_dir is not None:
        return session.worker_artifact_dir.parent
    return None


def validation_retry_hint_file(
    session: CoordinationSessionLike, workspace: WorkspaceLike
) -> Path | None:
    from ralph.phases.required_artifacts import (
        retry_hint_path,
    )

    drain = _session_drain(session)
    if drain is None:
        return None
    worker_namespace = _worker_namespace(session)
    if worker_namespace is not None:
        return worker_namespace / "tmp" / f"last_retry_error_{drain}.txt"
    return _workspace_root(workspace) / retry_hint_path(drain)


def validation_retry_fingerprint_file(
    session: CoordinationSessionLike, workspace: WorkspaceLike
) -> Path | None:
    from ralph.phases.required_artifacts import (
        retry_fingerprint_path,
    )

    drain = _session_drain(session)
    if drain is None:
        return None
    worker_namespace = _worker_namespace(session)
    if worker_namespace is not None:
        return worker_namespace / "tmp" / f"last_retry_fingerprint_{drain}.txt"
    return _workspace_root(workspace) / retry_fingerprint_path(drain)


def _decides_the_completion(session: CoordinationSessionLike, artifact_type: str) -> bool:
    required: object = read_attr(session, "required_artifact_type", None)
    return not isinstance(required, str) or required == artifact_type


def persist_validation_retry_hint(
    session: CoordinationSessionLike,
    workspace: WorkspaceLike,
    artifact_type: str,
    diagnostics: list[Diagnostic],
    deps: ArtifactHandlerDeps | None,
) -> None:
    from ralph.phases.required_artifacts import (
        build_validation_retry_hint,
        validation_retry_fingerprint,
    )

    if not _decides_the_completion(session, artifact_type):
        return
    backend = (deps or DEFAULT_ARTIFACT_HANDLER_DEPS).backend
    path = validation_retry_hint_file(session, workspace)
    if path is None:
        return
    backend.mkdir(path.parent, parents=True, exist_ok=True)
    prior_hint = backend.read_text(path) if backend.exists(path) else ""
    fingerprint_path = validation_retry_fingerprint_file(session, workspace)
    write_text_if_changed(
        backend,
        path,
        build_validation_retry_hint(
            artifact_type,
            shown_diagnostics(diagnostics),
            prior_hint=prior_hint,
        ),
    )
    if fingerprint_path is not None:
        backend.mkdir(fingerprint_path.parent, parents=True, exist_ok=True)
        write_text_if_changed(
            backend,
            fingerprint_path,
            validation_retry_fingerprint(artifact_type, diagnostics),
        )


def clear_validation_retry_hint_of(
    session: CoordinationSessionLike,
    workspace: WorkspaceLike,
    artifact_type: str,
    deps: ArtifactHandlerDeps | None,
) -> bool:
    return _decides_the_completion(session, artifact_type) and clear_validation_retry_hint(
        session, workspace, deps
    )


def clear_validation_retry_hint(
    session: CoordinationSessionLike,
    workspace: WorkspaceLike,
    deps: ArtifactHandlerDeps | None,
) -> bool:
    from ralph.phases.required_artifacts import (
        retry_hint_path,
    )

    backend = (deps or DEFAULT_ARTIFACT_HANDLER_DEPS).backend
    path = validation_retry_hint_file(session, workspace)
    if path is None:
        return False
    cleared = backend.exists(path)
    backend.unlink(path, missing_ok=True)
    fingerprint_path = validation_retry_fingerprint_file(session, workspace)
    if fingerprint_path is not None:
        cleared = backend.exists(fingerprint_path) or cleared
        backend.unlink(fingerprint_path, missing_ok=True)
    phase_name = session.phase if isinstance(session, _PhaseScopedSession) else None
    drain = _session_drain(session)
    if not isinstance(phase_name, str) or drain is None or phase_name == drain:
        return cleared
    worker_namespace = _worker_namespace(session)
    legacy_path = (
        worker_namespace / "tmp" / f"last_retry_error_{phase_name}.txt"
        if worker_namespace is not None
        else _workspace_root(workspace) / retry_hint_path(phase_name)
    )
    cleared = backend.exists(legacy_path) or cleared
    backend.unlink(legacy_path, missing_ok=True)
    return cleared
