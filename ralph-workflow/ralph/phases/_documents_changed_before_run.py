from __future__ import annotations

from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from git.exc import GitError
from loguru import logger

from ralph.git.changes_before_run import uncommitted_changes
from ralph.phases._commit_review_tripwires import DEFAULT_PROTECTED_DOCUMENTS
from ralph.phases._tripwire_finding import Finding
from ralph.phases._tripwire_report import TripwireReport

if TYPE_CHECKING:
    from pathlib import Path


def _names_a_protected_document(finding: Finding) -> bool:
    return (
        finding.path is not None and PurePosixPath(finding.path).name in DEFAULT_PROTECTED_DOCUMENTS
    )


def let_changes_from_before_the_run_pass(report: TripwireReport, root: Path) -> TripwireReport:
    if not any(_names_a_protected_document(finding) for finding in report.hard):
        return report
    try:
        from_before = frozenset(uncommitted_changes(root).from_before)
    except (GitError, OSError, RuntimeError, ValueError) as exc:
        logger.warning("Could not read which changes were here before the run: {}", exc)
        return report
    hard: list[Finding] = []
    soft = list(report.soft)
    for finding in report.hard:
        if _names_a_protected_document(finding) and finding.path in from_before:
            soft.append(
                Finding(
                    category=finding.category,
                    message=(
                        f"{finding.message}. It was like this before the run started, so no agent "
                        "of this run did it"
                    ),
                    path=finding.path,
                )
            )
        else:
            hard.append(finding)
    return TripwireReport(hard=tuple(hard), soft=tuple(soft))


__all__ = ["let_changes_from_before_the_run_pass"]
