from __future__ import annotations

import shlex
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Final

from ralph.language_detector import get_project_stack
from ralph.process.manager._supervisor import sanitize_process_environment
from ralph.project_policy import validators
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ralph.workspace.protocol import Workspace

CHECK_MODULE: Final[str] = "ralph.project_policy.check"


CHECK_LAUNCHER_REL_PATH: Final[str] = ".agent/tmp/policy-check"
READINESS_CHECK_COMMAND: Final[str] = f"sh {CHECK_LAUNCHER_REL_PATH}"


def write_check_launcher(workspace: Workspace) -> None:
    root = shlex.quote(workspace.absolute_path("."))
    workspace.write(
        CHECK_LAUNCHER_REL_PATH,
        f"cd {root} && exec {shlex.quote(sys.executable)} -m {CHECK_MODULE}\n",
    )


def main(argv: Sequence[str] | None = None) -> int:
    sanitize_process_environment()
    del argv
    workspace = FsWorkspace(Path.cwd())
    findings = validators.validate_readiness(workspace, get_project_stack(workspace))
    for finding in findings:
        sys.stdout.write(
            f"{finding.requirement_id} {finding.path}: {finding.missing_evidence}; "
            f"expected: {finding.required_outcome}\n"
        )
    sys.stdout.write(f"{len(findings)} readiness finding(s)\n")
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
