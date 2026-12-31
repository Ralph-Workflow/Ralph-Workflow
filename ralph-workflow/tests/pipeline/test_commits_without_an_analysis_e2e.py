from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from ralph.prompts.last_cycle import (
    LAST_CYCLE_PATH,
    commits_new_since,
    last_cycle_note,
    record_analysis_verdict,
    record_development_commit,
)
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(20)]


def _git(root: Path, *args: str) -> str:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    return subprocess.run(
        ("git", *identity, *args), cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def _commit(root: Path, name: str) -> str:
    (root / name).write_text(name, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", f"add {name}")
    return _git(root, "rev-parse", "HEAD")


def _verdict_then_fix(root: Path) -> tuple[FsWorkspace, str]:
    _git(root, "init", "-q", "-b", "main")
    (root / ".git" / "info" / "exclude").write_text(".agent\nPROMPT.md\n", encoding="utf-8")
    workspace = FsWorkspace(root)
    workspace.write("PROMPT.md", "Do the work")
    _commit(root, "shared")
    _git(root, "checkout", "-q", "-b", "work")
    (root / "shared").write_text("ours", encoding="utf-8")
    reviewed = _commit(root, "reviewed")
    workspace.write(".agent/verdict.md", "Finding.")
    record_analysis_verdict(
        workspace,
        run="run-1",
        artifact_type="verdict",
        artifact_path=".agent/verdict.md",
        status="failed",
        passed=False,
        commit=reviewed,
    )
    fix = _commit(root, "fix")
    record_development_commit(workspace, fix, "add fix\n\nBody.")
    return workspace, reviewed


def _rebase_onto_another_run(root: Path, *, conflict: bool) -> None:
    _git(root, "checkout", "-q", "main")
    if conflict:
        (root / "shared").write_text("theirs", encoding="utf-8")
    _commit(root, "upstream")
    _git(root, "checkout", "-q", "work")
    _git(root, "rebase", "-q", "-X", "theirs", "main")


@pytest.mark.parametrize("conflict", [False, True])
def test_a_rebase_keeps_own_and_other_commits_apart(tmp_path: Path, *, conflict: bool) -> None:
    workspace, reviewed = _verdict_then_fix(tmp_path)
    assert "1 commit after it.\n" in last_cycle_note(workspace, run="run-1")

    _rebase_onto_another_run(tmp_path, conflict=conflict)
    note = last_cycle_note(workspace, run="run-1")

    assert reviewed not in _git(tmp_path, "log", "--format=%H")
    assert (
        f"No analysis since `{reviewed[:12]}`: this run's commit phase made 1 commit after it."
        in note
    )
    assert "Another 1 commit arrived" in note
    head = _git(tmp_path, "rev-parse", "HEAD")
    assert f"- `{head[:12]}` add fix" in workspace.read(LAST_CYCLE_PATH)


def test_a_reviewed_commit_that_git_removed_is_no_crash_and_no_claim(tmp_path: Path) -> None:
    workspace, reviewed = _verdict_then_fix(tmp_path)
    _rebase_onto_another_run(tmp_path, conflict=False)
    _git(tmp_path, "reflog", "expire", "--expire=now", "--expire-unreachable=now", "--all")
    (tmp_path / ".git" / "ORIG_HEAD").unlink(missing_ok=True)
    _git(tmp_path, "gc", "-q", "--prune=now")

    assert commits_new_since(tmp_path, reviewed) is None
    note = last_cycle_note(workspace, run="run-1")
    assert "this run's commit phase made 1 commit after it. Ralph could not compare" in note
    assert "arrived on the branch in between" not in note
