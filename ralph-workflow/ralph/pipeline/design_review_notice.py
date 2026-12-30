from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.mcp.artifacts.design_verdict import DESIGN_VERDICT_ARTIFACT_TYPE
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed
from ralph.mcp.artifacts.markdown import parse_and_validate
from ralph.mcp.artifacts.markdown.specs.design_verdict import (
    DESIGN_VERDICT_SPEC,
    active_run_diagnostics,
)
from ralph.mcp.artifacts.md_draft_io import load_md_draft, md_draft_workspace_path

if TYPE_CHECKING:
    from ralph.policy.models import PipelinePolicy

_DEVELOPMENT_DRAIN: Final[str] = "development"
_COMMIT_ROLES: Final[frozenset[str]] = frozenset({"commit", "commit_review"})
_ARTIFACTS: Final[Path] = Path(".agent/artifacts")
_EARLIER_DRAFT: Final[Path] = Path(".agent/tmp/earlier_design_verdict_draft.md")
_SHOWN_ERRORS: Final[int] = 3
_ERROR_CHARS: Final[int] = 300


def _text_of(path: Path) -> str | None:
    return path.read_text(encoding="utf-8") if path.exists() else None


def _open_errors(draft: str) -> str:
    _, diagnostics = parse_and_validate(draft, DESIGN_VERDICT_SPEC)
    errors = [item for item in diagnostics if item.severity == "error"]
    errors += active_run_diagnostics(draft)
    shown = [
        f"{item.rule_id} {' '.join(item.message.split())[:_ERROR_CHARS]}"
        for item in errors[:_SHOWN_ERRORS]
    ]
    if len(errors) > _SHOWN_ERRORS:
        shown.append(f"and {len(errors) - _SHOWN_ERRORS} more")
    return "; ".join(shown)


def _unsubmitted_design_review(root: Path) -> str:
    try:
        draft = load_md_draft(root / _ARTIFACTS, DESIGN_VERDICT_ARTIFACT_TYPE)
        submitted = _text_of(root / _ARTIFACTS / f"{DESIGN_VERDICT_ARTIFACT_TYPE}.md")
        if draft is None or draft in (submitted, _text_of(root / _EARLIER_DRAFT)):
            return ""
        errors = _open_errors(draft)
    except (OSError, ValueError) as exc:
        logger.debug("The design review draft could not be checked: {}", exc)
        return ""
    return (
        "design review started but not submitted; draft: "
        f"{md_draft_workspace_path(DESIGN_VERDICT_ARTIFACT_TYPE)}; "
        + (f"error: {errors}" if errors else "the draft is valid")
    )


def _remember_the_earlier_draft(root: Path) -> None:
    try:
        draft = load_md_draft(root / _ARTIFACTS, DESIGN_VERDICT_ARTIFACT_TYPE)
        if draft is not None:
            (root / _EARLIER_DRAFT).parent.mkdir(parents=True, exist_ok=True)
            write_text_if_changed(DEFAULT_FILE_BACKEND, root / _EARLIER_DRAFT, draft)
    except (OSError, ValueError) as exc:
        logger.debug("The earlier design review draft could not be remembered: {}", exc)


def follow_design_review(
    root: Path, *, ended_phase: str, next_phase: str, policy: PipelinePolicy
) -> None:
    if ended_phase == next_phase:
        return
    ended, following = policy.phases.get(ended_phase), policy.phases.get(next_phase)
    if ended is not None and ended.drain == _DEVELOPMENT_DRAIN:
        notice = _unsubmitted_design_review(root)
        if notice:
            logger.warning("{}: {}", ended_phase, notice)
    same_cycle = ended is not None and ended.role in _COMMIT_ROLES
    if following is not None and following.drain == _DEVELOPMENT_DRAIN and not same_cycle:
        _remember_the_earlier_draft(root)


def design_review_analysis_notice(root: Path) -> str:
    notice = _unsubmitted_design_review(root)
    if not notice:
        return ""
    return (
        "## DESIGN REVIEW NOT SUBMITTED\n\n"
        f"{notice}.\n\n"
        "So no accepted design review covers this work. Weigh that where the plan changes what "
        "users see, and do not count the draft as a passed review. This blocks neither landing "
        "nor pushing."
    )


__all__ = ["design_review_analysis_notice", "follow_design_review"]
