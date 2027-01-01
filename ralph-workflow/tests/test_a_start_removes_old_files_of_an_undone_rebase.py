from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from ralph.config.models import UnifiedConfig
from ralph.git.kept_versions import keep_versions, store_files
from ralph.project_policy.integration_recovery import recover_interrupted_integration
from ralph.workspace.scope import WorkspaceScope

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.subprocess_e2e

_START = "ralph.project_policy.integration_recovery"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ("git", *args), cwd=root, check=True, capture_output=True, text=True
    ).stdout


def _kept_days_ago(root: Path, days: int) -> str:
    name = f"{days} days"
    (root / name).write_text(name, encoding="utf-8")
    version = ("100644", store_files(root, [name])[name])
    day = datetime.now(UTC).date() - timedelta(days=days)
    return keep_versions(root, "half-rebase", {"files": {name: version}}, today=day)


@pytest.mark.parametrize(
    "hindrance", ["", "paused here", "paused in the other worktree", "other worktree is away"]
)
def test_a_start_removes_what_an_undone_rebase_left_ninety_days_ago(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch, hindrance: str
) -> None:
    root = tmp_git_repo
    other = root.parent / "other"
    _git(root, "worktree", "add", "--quiet", "-b", "side", str(other))
    old, young = _kept_days_ago(root, 92), _kept_days_ago(root, 88)
    if hindrance == "paused here":
        (root / ".git/rebase-merge").mkdir()
    elif hindrance == "paused in the other worktree":
        (root / ".git/worktrees/other/rebase-merge").mkdir()
    elif hindrance:
        other.rename(other.with_name("unmounted"))
    monkeypatch.setattr(f"{_START}.build_recovery_context", lambda *_given: (None, None, None))
    monkeypatch.setattr(
        f"{_START}.run_auto_integrate_recovery_preamble", lambda *_given, **_named: None
    )

    recover_interrupted_integration(WorkspaceScope(root), UnifiedConfig(), lambda: None)

    left = _git(root, "for-each-ref", "--format=%(refname)", "refs/ralph-kept/half-rebase/")
    assert {*left.split()} == ({old, young} if hindrance else {young})
