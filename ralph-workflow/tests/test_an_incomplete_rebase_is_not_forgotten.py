from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from ralph.pipeline.auto_integrate_record import clear_record
from tests.test_no_commit_is_lost_when_git_is_killed_in_a_rebase import _OWN, _Picked

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(30)]

_STARTS = "ralph-rebase-starts.json"


class _Short(_Picked):
    def rebase_with(self, edit: str, *, recorded: bool = True) -> None:
        self.target = self.git(self.run, "rev-parse", "main")
        if recorded:
            self.recorded_as_ralphs(self.begun_at)
        self.git(self.run, "-c", f"sequence.editor=sed -i {edit}", "rebase", "-q", "-i", "main")

    def tried(self) -> str:
        self.recover()
        outcome = self.plan()
        return "" if outcome is None else outcome.last_reason or ""

    def own_on_main(self) -> list[str]:
        return sorted(self.subjects(f"{self.target}..main"))


@pytest.fixture
def project(tmp_path: Path) -> _Short:
    short = _Short(tmp_path)
    short.three_commits()
    return short


@pytest.mark.parametrize("since", ["nothing", "another commit", "the record is gone"])
def test_a_branch_the_rebase_shortened_does_not_land(project: _Short, since: str) -> None:
    project.rebase_with("/three/d")
    if since == "another commit":
        project.commit(project.run, "more.txt")
    if since == "the record is gone":
        clear_record(project.run)

    reasons = [project.tried() for _ in range(2)]
    project.commit(project.run, "later.txt")
    reasons.append(project.tried())

    assert project.own_on_main() == []
    assert all(f"`git cherry-pick {project.begun_at}`" in reason for reason in reasons)


def test_bringing_the_commit_back_lands_everything(project: _Short) -> None:
    project.rebase_with("/three/d")
    project.tried()

    project.git(project.run, "cherry-pick", project.begun_at)
    project.tried()

    assert project.own_on_main() == sorted(f"own {name}" for name in _OWN)
    assert json.loads((project.git_dir() / _STARTS).read_text(encoding="utf-8")) == {}


def test_a_commit_left_out_on_purpose_does_not_hold_the_landing(project: _Short) -> None:
    project.rebase_with("/three/d")
    project.tried()

    project.git(project.run, "commit", "--allow-empty", "-qC", project.begun_at)
    project.tried()

    assert project.own_on_main() == sorted(f"own {name}" for name in _OWN)
    assert "three.txt" not in project.git(project.run, "ls-tree", "--name-only", "main")


def test_a_rebase_somebody_else_shortened_lands(project: _Short) -> None:
    project.rebase_with("/three/d", recorded=False)

    project.tried()

    assert project.own_on_main() == ["own one", "own two"]


@pytest.mark.parametrize(
    "changed",
    [
        ("--author", "Somebody <else@example.invalid>"),
        ("--date", "2001-02-03T04:05:06Z"),
        ("-m", "own"),
    ],
)
def test_a_commit_with_another_author_or_message_does_not_land(
    project: _Short, changed: tuple[str, str]
) -> None:
    option, value = changed
    amend = f"git commit --amend --no-edit -q {option} '{value}'".replace(
        "--no-edit -q -m", "-q -m"
    )
    (project.main.parent / "amend").write_text(f"{amend}\n", encoding="utf-8")
    project.rebase_with(f"'/two/a exec sh {project.main.parent / 'amend'}'")

    reasons = [project.tried() for _ in range(2)]

    assert project.own_on_main() == []
    original = project.git(project.run, "rev-parse", f"{project.begun_at}~1")
    assert all(f"another author or message: {original} (now " in r for r in reasons)

    assert all(f"`git merge {project.begun_at}`" in reason for reason in reasons)

    project.git(project.run, "merge", "-q", "--no-edit", project.begun_at)
    project.tried()
    project.git(project.run, "merge-base", "--is-ancestor", project.begun_at, "main")


def test_an_unreadable_list_of_starts_is_named_and_written_anew(project: _Short) -> None:
    (project.git_dir() / _STARTS).write_text("[cut off", encoding="utf-8")

    project.recorded_as_ralphs(project.begun_at)

    starts = json.loads((project.git_dir() / _STARTS).read_text(encoding="utf-8"))
    assert list(starts) == [project.begun_at]
