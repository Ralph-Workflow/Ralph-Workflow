from __future__ import annotations

from typing import TYPE_CHECKING

from ralph.git.subprocess_runner import run_git
from ralph.project_policy import added_lint_bypasses

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ralph.git.proposal_seal import Seal

_SHOWN_BYPASSES = 10


def proposal_lint_bypasses(repo_root: Path, base: str, seal: Seal) -> tuple[str, ...]:
    result = run_git(
        (
            "-c",
            "core.quotePath=false",
            "diff",
            "-U0",
            "--no-color",
            "--no-ext-diff",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            base,
            seal.tree_sha,
        ),
        cwd=repo_root,
        label="commit-review:lint-bypass-diff",
    )
    if result.returncode != 0:
        return ()

    def reader(tree: str) -> Callable[[str], str | None]:
        def read(path: str) -> str | None:
            shown = run_git(
                ("show", f"{tree}:{path}"), cwd=repo_root, label="commit-review:lint-bypass-file"
            )
            return shown.stdout if shown.returncode == 0 else None

        return read

    return tuple(added_lint_bypasses(result.stdout, reader(base), reader(seal.tree_sha)))


def render_lint_bypass_reason(bypasses: tuple[str, ...]) -> str:
    shown = "; ".join(bypasses[:_SHOWN_BYPASSES])
    more = len(bypasses) - _SHOWN_BYPASSES
    suffix = f"; and {more} more" if more > 0 else ""
    return (
        f"The proposal adds {len(bypasses)} lint or type-check bypass(es): {shown}{suffix}. "
        "Inline suppressions are forbidden, and a lint or type-check rule is disabled, "
        "narrowed, or suppressed only for code the project does not own and cannot change, "
        "generated code, or the narrow boundary to a foreign API with no type information "
        "(FFI). Remove each bypass and fix the code the rule reports; never lower a rule, "
        "raise a threshold, or add an exclusion to make a check pass."
    )
