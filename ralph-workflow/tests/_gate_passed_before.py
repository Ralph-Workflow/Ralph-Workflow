from __future__ import annotations

from typing import TYPE_CHECKING

from ralph.pipeline.publication_gate import PublicationGateRun, check_publication_gate

if TYPE_CHECKING:
    from pathlib import Path


def gate_passed_before(root: Path) -> None:
    result = check_publication_gate(
        root,
        "HEAD",
        runner=lambda *_: PublicationGateRun(exit_code=0, output="ok\n"),
        tree_of=lambda *_: "9" * 40,
    )
    assert result is not None
    assert result.passed
