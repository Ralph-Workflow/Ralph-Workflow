from __future__ import annotations

from typing import TYPE_CHECKING, Final

from ralph.display.line_sanitizer import sanitize_display_line
from ralph.phases._commit_review_events import CommitReviewRejected
from ralph.phases._commit_review_tripwires import Finding
from ralph.phases.landed_revert_review import render_landed_revert_reason
from ralph.phases.lint_bypass_reason import render_lint_bypass_reason
from ralph.phases.policy_churn_review import render_policy_churn_reason
from ralph.policy.loader import effective_pipeline_file

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from ralph.project_policy import LintBypass

_CREDENTIAL_WAY_OUT: Final[str] = (
    "Remove a real credential from the file, revoke it, and read it from the environment or "
    "a secret store. A test that needs a key-shaped value uses the example key from the AWS "
    "documentation, AKIAIOSFODNN7EXAMPLE, which is accepted. Untrack or ignore a file only "
    "if it exists to hold secrets. Keep a file that other files need."
)
LARGE_BINARY_WAY_OUT: Final[str] = (
    "Make the binary smaller than the limit, or untrack or ignore it if it is generated. If the "
    "project needs the file at this size, move it out of the worktree, because every file in the "
    "worktree that git does not ignore is proposed again. Then say in your result where the file "
    "is. Only the user may raise the limit."
)
_UNSAFE_CONTENT_WAYS_OUT: Final[dict[str, str]] = {
    "secret": _CREDENTIAL_WAY_OUT,
    "binary_size": LARGE_BINARY_WAY_OUT,
}
UNSAFE_SURVIVAL_CATEGORIES: Final[frozenset[str]] = frozenset(_UNSAFE_CONTENT_WAYS_OUT)

_NAMED_FILES: Final[int] = 3
_NAME_CHARS: Final[int] = 120
_ENTRY_CHARS: Final[int] = 200


def surviving_unsafe_reason(findings: tuple[Finding, ...]) -> str:
    rendered = []
    for finding in findings:
        location = finding.path or "<unknown path>"
        count = f" (count {finding.count})" if finding.count is not None else ""
        rendered.append(f"{finding.category} at {location!r}{count}: {finding.message}")
    ways_out = " ".join(
        _UNSAFE_CONTENT_WAYS_OUT[category]
        for category in sorted({finding.category for finding in findings})
    )
    return (
        f"Unsafe content survived the commit-review edit step: {len(findings)} finding(s) "
        f"remain in the sealed proposal ({'; '.join(rendered)}). The proposal is rejected on "
        f"the engine's own evidence. {ways_out}"
    )


def engine_rejection(
    surviving: tuple[Finding, ...],
    bypasses: tuple[LintBypass, ...],
    churn: tuple[str, ...],
    reverts: tuple[str, ...],
    *,
    ref: str,
    binary_size_limit: int,
    repo_root: Path,
) -> CommitReviewRejected | None:
    other_defects = [
        (reason, defect)
        for reason, defect in (
            (
                render_lint_bypass_reason(bypasses, repo_root) if bypasses else "",
                "adds lint suppressions",
            ),
            (
                render_policy_churn_reason(churn) if churn else "",
                "weakens or churns the policy documents",
            ),
            (
                render_landed_revert_reason(reverts) if reverts else "",
                "undoes work that has already landed",
            ),
        )
        if reason
    ]
    if not surviving and not other_defects:
        return None
    unsafe = [surviving_unsafe_reason(surviving)] if surviving else []
    return CommitReviewRejected(
        reason="\n\n".join((*unsafe, *(reason for reason, _ in other_defects))),
        ref=ref,
        hard=True,
        fixable_in_place=True,
        note=sent_back_note(
            surviving,
            binary_size_limit=binary_size_limit,
            limit_file=effective_pipeline_file(repo_root),
            other_defects=[defect for _, defect in other_defects],
        ),
    )


def stage_one_note(findings: Sequence[Finding]) -> str:
    return _named([finding.message for finding in findings], "; ")


def named_large_files(findings: Sequence[Finding], *, binary_size_limit: int) -> str:
    large = [f"{_shown(finding.path)} ({finding.count or 0:,} bytes)" for finding in findings]
    return f"{_files(len(large))} too large: {_named(large)}, limit {binary_size_limit:,} bytes"


def sent_back_note(
    findings: Sequence[Finding],
    *,
    binary_size_limit: int,
    limit_file: Path,
    other_defects: Sequence[str] = (),
) -> str:
    large = [finding for finding in findings if finding.category == "binary_size"]
    secret = sorted({_shown(finding.path) for finding in findings if finding.category == "secret"})
    notes = []
    if large:
        notes.append(
            f"{named_large_files(large, binary_size_limit=binary_size_limit)}. "
            f"To allow it, set a higher binary_size_limit under [commit_review] in {limit_file}"
        )
    if secret:
        notes.append(f"{_files(len(secret))} with a possible secret: {_named(secret)}")
    return "; ".join((*notes, *other_defects))


def _files(count: int) -> str:
    return "1 file" if count == 1 else f"{count} files"


def _shown(path: str | None) -> str:
    return sanitize_display_line(repr(path or "<unknown path>"), _NAME_CHARS)


def _named(names: list[str], between: str = ", ") -> str:
    more = len(names) - _NAMED_FILES
    shown = [sanitize_display_line(name, _ENTRY_CHARS) for name in names[:_NAMED_FILES]]
    return between.join(shown) + (f" and {more} more" if more > 0 else "")


__all__ = [
    "LARGE_BINARY_WAY_OUT",
    "UNSAFE_SURVIVAL_CATEGORIES",
    "Finding",
    "engine_rejection",
    "named_large_files",
    "sent_back_note",
    "stage_one_note",
    "surviving_unsafe_reason",
]
