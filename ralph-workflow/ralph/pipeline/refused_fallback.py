from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from ralph.agents._broker_secret import parent_broker_secret
from ralph.agents.completion_signals import worker_submission_paths
from ralph.mcp.artifacts.canonical_submit import (
    check_fallback_artifact,
    fallback_artifact_path,
    promote_fallback_artifact,
)
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed
from ralph.mcp.artifacts.markdown import MarkdownArtifactError
from ralph.mcp.artifacts.md_draft_io import is_newer, md_draft_path, save_md_draft
from ralph.mcp.tools._shown_diagnostics import shown_diagnostics
from ralph.phases.required_artifacts import (
    build_validation_retry_hint,
    retry_fingerprint_path_for_hint,
    validation_retry_fingerprint,
)

if TYPE_CHECKING:
    from ralph.mcp.artifacts.markdown import Diagnostic
    from ralph.phases.required_artifacts import RequiredArtifact


def take_result_file(workspace_root: Path, artifact: RequiredArtifact, run_id: str) -> bool:
    fallback, artifact_dir, handoff_dir = worker_submission_paths(
        workspace_root, artifact.artifact_type, artifact.artifact_path
    )
    try:
        taken = promote_fallback_artifact(
            workspace_root,
            artifact.artifact_type,
            run_id=run_id,
            receipt_secret=parent_broker_secret(),
            fallback_path=fallback,
            artifact_dir=artifact_dir,
            handoff_dir=handoff_dir,
        )
    except (OSError, RuntimeError, ValueError, ExceptionGroup) as exc:
        logger.warning("The {} left as a file was not taken: {}", artifact.artifact_type, exc)
        return False
    return taken is not None


def keep_refused_fallback(
    workspace_root: Path,
    artifact: RequiredArtifact,
    hint_name: str,
    *,
    written_directly: bool = False,
) -> bool:
    worker_fallback, worker_dir, _ = worker_submission_paths(
        workspace_root, artifact.artifact_type, artifact.artifact_path
    )
    fallback = worker_fallback or fallback_artifact_path(workspace_root, artifact.artifact_type)
    artifact_dir = worker_dir or workspace_root / ".agent" / "artifacts"
    refused = (
        workspace_root / artifact.artifact_path
        if written_directly and not fallback.is_file()
        else fallback
    )
    try:
        draft = md_draft_path(artifact_dir, artifact.artifact_type)
        if not refused.is_file() or (draft.exists() and not is_newer(refused, draft)):
            return False
        diagnostics = _why_refused(workspace_root, artifact.artifact_type, refused, artifact_dir)
        if not diagnostics:
            return False
        save_md_draft(artifact_dir, artifact.artifact_type, refused.read_text(encoding="utf-8"))
        _write_hint(fallback.with_name(hint_name), artifact.artifact_type, diagnostics)
        refused.unlink()
    except (OSError, ValueError) as exc:
        logger.warning("The refused file {} could not be kept as a draft: {}", refused.name, exc)
        return False
    logger.warning(
        "The {} the agent left as a file was refused: {}. It is kept as a draft, and the next "
        "attempt is told what to repair",
        artifact.artifact_type,
        ", ".join(sorted({item.rule_id for item in diagnostics})),
    )
    return True


def _why_refused(
    workspace_root: Path, artifact_type: str, fallback: Path, artifact_dir: Path
) -> list[Diagnostic]:
    try:
        check_fallback_artifact(
            workspace_root, artifact_type, fallback=fallback, artifact_dir=artifact_dir
        )
    except MarkdownArtifactError as exc:
        return exc.diagnostics
    return []


def _write_hint(hint: Path, artifact_type: str, diagnostics: list[Diagnostic]) -> None:
    prior = hint.read_text(encoding="utf-8") if hint.is_file() else ""
    write_text_if_changed(
        DEFAULT_FILE_BACKEND,
        hint,
        build_validation_retry_hint(
            artifact_type, shown_diagnostics(diagnostics), prior_hint=prior
        ),
    )
    write_text_if_changed(
        DEFAULT_FILE_BACKEND,
        Path(retry_fingerprint_path_for_hint(hint.as_posix())),
        validation_retry_fingerprint(artifact_type, diagnostics),
    )


__all__ = ["keep_refused_fallback", "take_result_file"]
