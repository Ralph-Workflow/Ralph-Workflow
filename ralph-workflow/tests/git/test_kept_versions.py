from __future__ import annotations

import subprocess
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.config.models import UnifiedConfig
from ralph.git.kept_versions import keep_versions, remove_old_versions, store_files
from ralph.project_policy import integration_recovery
from ralph.workspace.scope import WorkspaceScope

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.subprocess_e2e

_DAY = date(2027, 1, 31)


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ("git", *args), cwd=root, check=True, capture_output=True, text=True
    ).stdout


def test_every_part_is_kept_with_its_bytes_modes_parents_and_message(tmp_git_repo: Path) -> None:
    root = tmp_git_repo
    _git(root, "config", "core.autocrlf", "input")
    (root / "web").mkdir()
    (root / "web/a b.css").write_bytes(b"one\r\n")
    (root / "run").write_text("two\n", encoding="utf-8")
    oids = store_files(root, ["web/a b.css", "run"])
    head = _git(root, "rev-parse", "HEAD").strip()

    ref = keep_versions(
        root,
        "trial",
        {
            "files": {"web/a b.css": ("100644", oids["web/a b.css"])},
            "stage-2": {"run": ("100755", oids["run"]), "module": ("160000", head)},
        },
        message="deleted: old",
        parents=(head,),
        today=_DAY,
    )

    commit = _git(root, "rev-parse", ref).strip()
    assert ref == f"refs/ralph-kept/trial/2027-01-31_{commit}"
    assert _git(root, "cat-file", "-s", f"{ref}:files/web/a b.css") == "5\n"
    assert _git(root, "ls-tree", f"{ref}:stage-2").split() == [
        *("160000", "commit", head, "module"),
        *("100755", "blob", oids["run"], "run"),
    ]
    assert _git(root, "show", "-s", "--format=%P|%an|%b", ref).strip() == (
        f"{head}|Ralph Workflow|deleted: old"
    )


def test_a_version_that_got_lost_on_the_way_is_an_error(tmp_git_repo: Path) -> None:
    (tmp_git_repo / "a").write_text("one\n", encoding="utf-8")
    version = ("100644", store_files(tmp_git_repo, ["a"])["a"])

    with pytest.raises(RuntimeError, match="does not hold every version"):
        keep_versions(tmp_git_repo, "trial", {"files": {"a": version, "a/b": version}})


def test_a_version_git_does_not_have_is_an_error(tmp_git_repo: Path) -> None:
    with pytest.raises(RuntimeError):
        keep_versions(tmp_git_repo, "trial", {"files": {"a": ("100644", "1" * 40)}})

    assert _git(tmp_git_repo, "for-each-ref", "refs/ralph-kept/") == ""


@pytest.fixture
def warnings() -> Iterator[list[str]]:
    told: list[str] = []
    sink = logger.add(told.append, level="WARNING")
    yield told
    logger.remove(sink)


def _keep(root: Path, name: str, day: date) -> str:
    (root / name).write_text(name, encoding="utf-8")
    version = ("100644", store_files(root, [name])[name])
    return keep_versions(root, name, {"files": {name: version}}, today=day)


def _refs(root: Path) -> set[str]:
    return {*_git(root, "for-each-ref", "--format=%(refname)", "refs/ralph-kept/").split()}


def _record(folder: Path) -> Path:
    return folder / "record.json"


def test_versions_are_removed_after_ninety_days_unless_something_names_them(
    tmp_git_repo: Path,
) -> None:
    root = tmp_git_repo
    other = root.parent / "other worktree"
    _git(root, "worktree", "add", "--quiet", "-b", "side", str(other))
    last_day = _DAY - timedelta(days=90)
    fresh = _keep(root, "fresh", last_day)
    old = _keep(root, "old", last_day - timedelta(days=1))
    named = _keep(root, "named", last_day - timedelta(days=1))
    by_commit = _keep(root, "by-commit", last_day - timedelta(days=1))
    undated = ["refs/ralph-kept/old/2026-02-30_" + "1" * 40, "refs/ralph-kept/old/by-hand"]
    for ref in undated:
        _git(root, "update-ref", ref, "HEAD")
    _record(root).write_text(f'{{"kept": "{named}"}}', encoding="utf-8")
    _record(other).write_text(f'{{"commit": "{by_commit.rpartition("_")[2]}"}}', encoding="utf-8")

    remove_old_versions(root, _record, today=_DAY)

    assert _refs(root) == {fresh, named, by_commit, *undated}
    assert old not in _refs(root)


@pytest.mark.parametrize("marker", ["rebase-merge", "worktrees/other/rebase-merge"])
def test_nothing_is_removed_while_an_operation_is_paused(
    tmp_git_repo: Path, marker: str, warnings: list[str]
) -> None:
    root = tmp_git_repo
    _git(root, "worktree", "add", "--quiet", str(root.parent / "other"))
    old = _keep(root, "old", date(2026, 1, 1))
    (root / ".git" / marker).mkdir()

    remove_old_versions(root, _record, today=_DAY)

    assert _refs(root) == {old}
    assert f"see {root / '.git' / marker}" in "".join(warnings)


def test_nothing_is_removed_while_a_worktree_is_not_there(
    tmp_git_repo: Path, warnings: list[str]
) -> None:
    other = tmp_git_repo.parent / "other"
    _git(tmp_git_repo, "worktree", "add", "--quiet", str(other))
    other.rename(other.with_name("unmounted"))
    old = _keep(tmp_git_repo, "old", date(2026, 1, 1))

    remove_old_versions(tmp_git_repo, _record, today=_DAY)

    assert _refs(tmp_git_repo) == {old}
    assert f"the worktree {other} is not there" in "".join(warnings)
    assert len(warnings) == 1

    remove_old_versions(tmp_git_repo, _record, today=_DAY)

    assert len(warnings) == 1
    assert _refs(tmp_git_repo) == {old}
    assert warnings[0].index("do nothing") < warnings[0].index("deleted for good")
    command = warnings[0].split("`")[1]
    assert command == f"git -C {tmp_git_repo} worktree remove {other}"
    _git(tmp_git_repo, *command.split()[3:])
    remove_old_versions(tmp_git_repo, _record, today=_DAY)

    assert _refs(tmp_git_repo) == set()
    assert not (tmp_git_repo / ".git/ralph-missing-worktrees").exists()


def test_a_worktree_that_goes_missing_again_is_named_again(
    tmp_git_repo: Path, warnings: list[str]
) -> None:
    other = tmp_git_repo.parent / "other"
    away = other.with_name("unmounted")
    _git(tmp_git_repo, "worktree", "add", "--quiet", str(other))
    for day in (1, 2):
        old = _keep(tmp_git_repo, "old", date(2026, 1, day))
        other.rename(away)
        remove_old_versions(tmp_git_repo, _record, today=_DAY)
        assert _refs(tmp_git_repo) == {old}
        assert len(warnings) == day
        away.rename(other)
        remove_old_versions(tmp_git_repo, _record, today=_DAY)
        assert _refs(tmp_git_repo) == set()


def test_a_removed_version_can_be_brought_back_with_the_command_in_the_log(
    tmp_git_repo: Path,
) -> None:
    told: list[str] = []
    old = _keep(tmp_git_repo, "old", date(2026, 1, 1))
    sink = logger.add(told.append, level="INFO")
    try:
        remove_old_versions(tmp_git_repo, _record, today=_DAY)
    finally:
        logger.remove(sink)
    assert _refs(tmp_git_repo) == set()
    (line,) = [line for line in told if "brings it back" in line]

    _git(tmp_git_repo, *line.split("`")[1].split()[3:])

    assert _refs(tmp_git_repo) == {old}
    assert _git(tmp_git_repo, "show", f"{old}:files/old") == "old"


def test_nothing_is_removed_when_a_record_cannot_be_read(tmp_git_repo: Path) -> None:
    old = _keep(tmp_git_repo, "old", date(2026, 1, 1))
    _record(tmp_git_repo).mkdir()

    remove_old_versions(tmp_git_repo, _record, today=_DAY)

    assert _refs(tmp_git_repo) == {old}


def test_a_start_removes_old_versions(tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _nothing(*_given: object, **_named: object) -> None:
        return None

    monkeypatch.setattr(
        integration_recovery, "build_recovery_context", lambda *_given: (None, None, None)
    )
    monkeypatch.setattr(integration_recovery, "run_auto_integrate_recovery_preamble", _nothing)
    _keep(tmp_git_repo, "old", date(2020, 1, 1))

    integration_recovery.recover_interrupted_integration(
        WorkspaceScope(tmp_git_repo), UnifiedConfig(), _nothing
    )

    assert _refs(tmp_git_repo) == set()


def test_no_file_behind_a_link_gets_into_gits_store(tmp_git_repo: Path) -> None:
    outside = tmp_git_repo.parent / "outside"
    outside.mkdir()
    (outside / "secret").write_text("theirs\n", encoding="utf-8")
    (tmp_git_repo / "link").symlink_to(outside)
    (tmp_git_repo / "file").symlink_to(outside / "secret")

    for path in ("link/secret", "file"):
        with pytest.raises(RuntimeError, match=f"a link leads to {path}"):
            store_files(tmp_git_repo, [path])


@pytest.mark.parametrize("branch", ["main", "feature"])
def test_a_reference_that_only_points_to_a_branch_never_removes_it(
    tmp_git_repo: Path, warnings: list[str], branch: str
) -> None:
    _git(tmp_git_repo, "branch", "-f", "feature")
    _git(tmp_git_repo, "checkout", "-q", "--detach")
    _git(tmp_git_repo, "branch", "-f", "main")
    old = _DAY - timedelta(days=91)
    name = f"refs/ralph-kept/trial/{old.isoformat()}_{'a' * 40}"
    _git(tmp_git_repo, "symbolic-ref", name, f"refs/heads/{branch}")
    real = _keep(tmp_git_repo, "other", old)

    remove_old_versions(tmp_git_repo, _record, today=_DAY)

    assert _git(tmp_git_repo, "rev-parse", "--verify", f"refs/heads/{branch}")
    assert name in _refs(tmp_git_repo)
    assert real not in _refs(tmp_git_repo)
    assert len([line for line in warnings if f"`git symbolic-ref -d {name}`" in line]) == 1
