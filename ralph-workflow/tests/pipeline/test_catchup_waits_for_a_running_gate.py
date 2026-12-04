from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.git.git_command_queue import is_lease_held
from ralph.git.subprocess_runner import GitRunOptions, run_git
from ralph.pipeline.publication_gate import PublicationGateRun, check_publication_gate

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.timeout_seconds(10)

_OPTIONS = GitRunOptions(timeout=30.0)


def _init_repo(root: Path) -> None:
    result = run_git(("init", "-b", "main"), cwd=root, label="gate-lease-test", options=_OPTIONS)
    assert result.returncode == 0
    policy = root / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(
        "# Verification policy\n\n"
        "RALPH-FACT: authoritative_verify_command: `make -C ralph-workflow verify` "
        "(runs the fail-closed prerequisites, then the verify steps).\n",
        encoding="utf-8",
    )


def test_the_checkout_lease_is_held_while_the_gate_runs_so_catchup_cannot_move_it(
    tmp_path: Path,
) -> None:
    _init_repo(tmp_path)
    held_during_run: list[bool] = []

    def runner(_command: str, cwd: Path, _timeout: float) -> PublicationGateRun:
        held_during_run.append(is_lease_held(cwd))
        return PublicationGateRun(exit_code=0, output="", timed_out=False)

    result = check_publication_gate(
        tmp_path, "HEAD", runner=runner, tree_of=lambda _root, _sha: "a" * 40
    )

    assert result is not None
    assert held_during_run == [True]
    assert is_lease_held(tmp_path) is False
