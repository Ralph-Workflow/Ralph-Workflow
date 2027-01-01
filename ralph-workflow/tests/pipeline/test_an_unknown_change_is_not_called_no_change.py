from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.workspace.probe import DefaultWorkspaceChangeProbe
from tests.plan_fixtures import development_result_markdown
from tests.scenarios._run_soak import AgentCall, SoakRun, git

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(60)]


def test_work_of_a_try_whose_change_is_unknown_still_reaches_the_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def work_without_a_result(soak: SoakRun, _call: AgentCall) -> bool:
        (soak.root / "src" / "late.py").write_text("LATE = 1\n", encoding="utf-8")
        return True

    def only_report(soak: SoakRun, _call: AgentCall) -> bool:
        (soak.root / ".agent" / "artifacts" / "development_result.md").write_text(
            development_result_markdown("example"), encoding="utf-8"
        )
        return True

    monkeypatch.setattr(DefaultWorkspaceChangeProbe, "has_changed", lambda *_args: None)
    soak = SoakRun(
        tmp_path,
        monkeypatch,
        hooks={("development", 1): work_without_a_result, ("development", 2): only_report},
    )
    soak.seed()

    outcome = soak.run()

    assert outcome.phases.count("development") == 2, outcome.describe()
    assert "development_commit_review" in outcome.phases, outcome.describe()
    assert "src/late.py" in git(soak.root, "ls-tree", "-r", "--name-only", "HEAD").splitlines()
