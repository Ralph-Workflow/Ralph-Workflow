from __future__ import annotations

import subprocess
from datetime import date
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.git.kept_versions import remove_old_versions
from ralph.pipeline.auto_integrate_record import IntegrationRecord, record_path, write_record

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

pytestmark = pytest.mark.subprocess_e2e

_TODAY = date(2027, 1, 31)


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ("git", *args), cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def warnings() -> Iterator[list[str]]:
    told: list[str] = []
    sink = logger.add(told.append, level="WARNING", format="{message}")
    yield told
    logger.remove(sink)


@pytest.fixture
def other(tmp_git_repo: Path) -> Path:
    folder = tmp_git_repo.parent / "other"
    _git(tmp_git_repo, "worktree", "add", "--quiet", "-b", "side", str(folder))
    return folder


def _old_ref(root: Path, commit: str) -> str:
    ref = f"refs/ralph-kept/left-out/2026-01-01_{commit}"
    _git(root, "update-ref", ref, commit)
    return ref


def _refs(root: Path) -> set[str]:
    return {*_git(root, "for-each-ref", "--format=%(refname)", "refs/ralph-kept/").split()}


@pytest.mark.parametrize("recorded_in", ["this worktree", "the other worktree"])
@pytest.mark.parametrize("project", ["", "apps/it's mine"])
def test_an_open_record_of_a_project_in_a_subfolder_keeps_its_commits(
    tmp_git_repo: Path, other: Path, recorded_in: str, project: str
) -> None:
    root = tmp_git_repo
    for tree in (root, other):
        (tree / project).mkdir(parents=True, exist_ok=True)
    before = _git(root, "rev-parse", "HEAD")
    unnamed = _git(root, "commit-tree", "HEAD^{tree}", "-m", "nothing names this one")
    named, old = _old_ref(root, before), _old_ref(root, unnamed)
    owner = root if recorded_in == "this worktree" else other
    write_record(
        owner / project,
        IntegrationRecord(
            phase="integrating", target="main", pre_feature_sha=before, pre_target_sha=before
        ),
    )

    remove_old_versions(root / project, record_path, today=_TODAY)

    assert old not in _refs(root)
    assert _refs(root) == {named}


@pytest.mark.parametrize(
    "fault", ["folder link leads nowhere", "file link leads nowhere", "no permission", "cut off"]
)
@pytest.mark.parametrize("recorded_in", ["this worktree", "the other worktree"])
def test_nothing_is_removed_while_a_record_cannot_be_read(
    tmp_git_repo: Path, other: Path, warnings: list[str], fault: str, recorded_in: str
) -> None:
    owner = tmp_git_repo if recorded_in == "this worktree" else other
    ref = _old_ref(tmp_git_repo, _git(tmp_git_repo, "rev-parse", "HEAD"))
    record = record_path(owner)
    if fault == "folder link leads nowhere":
        record.parent.symlink_to(owner.parent / "not mounted")
    else:
        record.parent.mkdir()
        if fault == "file link leads nowhere":
            record.symlink_to(owner.parent / "not mounted")
        else:
            record.write_text('{"phase": "integrating", "pre_feature_sha": "', encoding="utf-8")
    if fault == "no permission":
        record.write_text("{}", encoding="utf-8")
        record.parent.chmod(0o000)

    try:
        remove_old_versions(tmp_git_repo, record_path, today=_TODAY)
    finally:
        if fault == "no permission":
            record.parent.chmod(0o700)

    assert _refs(tmp_git_repo) == {ref}
    (told,) = warnings
    assert str(record) in told
    assert "move it away if no landing is open there" in told

    moved = record.parent if fault == "folder link leads nowhere" else record
    moved.rename(moved.with_name("moved away"))
    remove_old_versions(tmp_git_repo, record_path, today=_TODAY)

    assert _refs(tmp_git_repo) == set()
    assert len(warnings) == 1
