from __future__ import annotations

from typing import TYPE_CHECKING

from ralph.git._diff_options import EVERY_CHANGE_PATCH_ARGS
from ralph.git.subprocess_runner import run_git
from ralph.project_policy import added_lint_bypasses

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ralph.git.proposal_seal import Seal
    from ralph.project_policy import LintBypass


def proposal_lint_bypasses(repo_root: Path, base: str, seal: Seal) -> tuple[LintBypass, ...]:
    result = run_git(
        (
            "-c",
            "core.quotePath=false",
            "diff",
            "-U0",
            *EVERY_CHANGE_PATCH_ARGS,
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
