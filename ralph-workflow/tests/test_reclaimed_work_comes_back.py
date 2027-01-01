from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.git import git_command_queue
from ralph.pipeline.auto_integrate_ff import fast_forward_target
from ralph.pipeline.resolution_outcome import ResolvedOutcome

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from ralph.git.git_run_result import GitRunResult

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(30)]

_BASE = "one\ntwo\nthree\nfour\nfive\nsix\nseven\n"
_MINE = _BASE.replace("one", "mine")
_COMMAND = "Bring your changes back on top of today's files with: "
_CLEARING = "*read-tree\\ -m\\ -u*"
_DOCS = Path(__file__).resolve().parent.parent / "docs"


class _Checkout:
    def __init__(self, base: Path, git: str) -> None:
        self.real_git = git
        self._shim = base / "bin" / "git"
        self._shim.parent.mkdir()
        self.when()
        self.root = base / "my project"
        self.root.mkdir()
        self.git("init", "-qb", "main")
        self.git("config", "user.name", "Ralph Test")
        self.git("config", "user.email", "test@ralph.internal")
        for name in ("shared.txt", "landed.txt", "staged.txt"):
            self.write(name, _BASE)
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.run = base / "run"
        self.git("worktree", "add", "-q", "-b", "feature", str(self.run))
        self.warnings: list[str] = []

    def git(self, *args: str, at: Path | None = None, check: bool = True) -> str:
        done = subprocess.run(
            [self.real_git, *args],
            cwd=at or self.root,
            check=check,
            capture_output=True,
            text=True,
            timeout=20,
        )
        return done.stdout.strip()

    def when(self, pattern: str = "", action: str = "", *, fails: bool = False) -> None:
        run = "" if fails else f'{self.real_git} "$@"; '
        rule = f'case "$*" in {pattern}) {run}{action}; exit {int(fails)};; esac'
        self._shim.write_text(
            f'#!/bin/sh\n{rule if pattern else ""}\nexec {self.real_git} "$@"\n', encoding="utf-8"
        )
        self._shim.chmod(0o755)

    def write(self, name: str, text: str, *, at: Path | None = None) -> None:
        ((at or self.root) / name).write_text(text, encoding="utf-8")

    def text(self, name: str) -> str:
        return (self.root / name).read_text(encoding="utf-8")

    def land(self, name: str, text: str) -> bool:
        self.write(name, text, at=self.run)
        self.git("add", "-A", "-f", at=self.run)
        self.git("commit", "-qm", f"lands {name}", at=self.run)
        return self.land_again()

    def land_again(self) -> bool:
        tip = self.git("rev-parse", "HEAD", at=self.run)
        return isinstance(fast_forward_target(self.run, "main", tip), ResolvedOutcome)

    def snapshots(self) -> list[str]:
        refs = self.git("for-each-ref", "--format=%(refname)", "refs/ralph-reclaim")
        return refs.splitlines()

    def leave_work(self) -> None:
        self.write("shared.txt", _MINE)
        self.write("staged.txt", _MINE)
        self.git("add", "staged.txt")
        self.write("mine.txt", "new\n")

    def bring_back(self) -> int:
        (said,) = [line for line in self.warnings if _COMMAND in line]
        command = shlex.split(said.partition(_COMMAND)[2])
        return subprocess.run(command, capture_output=True, check=False, timeout=20).returncode


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Checkout]:
    git = shutil.which("git")
    assert git is not None
    made = _Checkout(tmp_path, git)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    sink = logger.add(
        lambda message: made.warnings.append(str(message)), level="WARNING", format="{message}"
    )
    yield made
    logger.remove(sink)


def test_the_shown_command_brings_back_only_the_persons_changes(checkout: _Checkout) -> None:
    checkout.leave_work()
    landed = _BASE.replace("seven", "landed")
    assert checkout.land("shared.txt", landed)
    assert checkout.land("landed.txt", landed)
    assert checkout.land("new.txt", landed)
    assert checkout.git("status", "--porcelain") == ""

    assert checkout.bring_back() == 0

    assert checkout.text("shared.txt") == landed.replace("one", "mine")
    assert checkout.text("staged.txt") == _MINE
    assert checkout.text("mine.txt") == "new\n"
    assert checkout.text("landed.txt") == checkout.text("new.txt") == landed
    changed = checkout.git("diff", "--name-only", "HEAD").splitlines()
    assert changed == ["mine.txt", "shared.txt", "staged.txt"]


def test_the_shown_command_marks_a_conflict(checkout: _Checkout) -> None:
    checkout.leave_work()
    assert checkout.land("shared.txt", _BASE.replace("one", "landed"))

    assert checkout.bring_back() != 0

    assert checkout.git("diff", "--name-only", "--diff-filter=U") == "shared.txt"
    assert {"landed", "mine", "======="} <= set(checkout.text("shared.txt").splitlines())


def test_the_shown_command_never_overwrites_newer_edits(checkout: _Checkout) -> None:
    checkout.leave_work()
    assert checkout.land("shared.txt", _BASE.replace("seven", "landed"))
    checkout.write("shared.txt", "newer\n")

    assert checkout.bring_back() != 0

    assert checkout.text("shared.txt") == "newer\n"
    assert not (checkout.root / "mine.txt").exists()


@pytest.mark.parametrize("name", ["shared.txt", "mine.txt", "deleted.txt"])
def test_text_saved_after_the_snapshot_is_never_cleared(checkout: _Checkout, name: str) -> None:
    checkout.write("deleted.txt", _BASE)
    checkout.git("add", "-A")
    checkout.git("commit", "-qm", "one more")
    checkout.git("rebase", "-q", "main", at=checkout.run)
    checkout.leave_work()
    (checkout.root / "deleted.txt").unlink()
    before = checkout.git("diff", "--cached", "--name-status")
    late = shlex.quote(str(checkout.root / name))
    checkout.when("*update-ref\\ refs/ralph-reclaim*", f"echo late >> {late}")

    assert not checkout.land("shared.txt", _BASE.replace("seven", "landed"))

    assert checkout.text(name).endswith("late\n")
    assert checkout.text("staged.txt") == _MINE
    assert checkout.git("diff", "--cached", "--name-status") == before
    checkout.when()
    assert checkout.land_again()
    assert checkout.text("shared.txt") == _BASE.replace("seven", "landed")


@pytest.mark.parametrize(
    "done_before_it_failed",
    [
        "true",
        "{git} checkout -q HEAD -- shared.txt deleted.txt && rm mine.txt",
        "rm shared.txt mine.txt",
        '{git} "$@"',
    ],
    ids=["nothing", "half", "killed between delete and write", "everything"],
)
def test_a_clearing_that_fails_puts_everything_back(
    checkout: _Checkout, done_before_it_failed: str
) -> None:
    checkout.write("deleted.txt", _BASE)
    checkout.git("add", "-A")
    checkout.git("commit", "-qm", "one more")
    checkout.git("rebase", "-q", "main", at=checkout.run)
    checkout.leave_work()
    (checkout.root / "deleted.txt").unlink()
    before = checkout.git("status", "--porcelain")
    checkout.when(_CLEARING, done_before_it_failed.format(git=checkout.real_git), fails=True)

    assert not checkout.land("shared.txt", _BASE.replace("seven", "landed"))

    assert len(checkout.snapshots()) == 1
    assert checkout.git("status", "--porcelain") == before
    assert checkout.text("shared.txt") == checkout.text("staged.txt") == _MINE
    assert checkout.text("mine.txt") == "new\n"
    checkout.when()
    assert checkout.land_again()


def test_putting_back_never_replaces_text_saved_meanwhile(checkout: _Checkout) -> None:
    checkout.leave_work()
    late = "rm staged.txt; echo late > shared.txt; echo late > mine.txt"
    checkout.when(_CLEARING, late, fails=True)

    assert not checkout.land("shared.txt", _BASE.replace("seven", "landed"))

    assert checkout.text("shared.txt") == checkout.text("mine.txt") == "late\n"
    assert checkout.text("staged.txt") == _MINE


def test_refused_clearings_never_push_out_work_that_was_cleared(checkout: _Checkout) -> None:
    checkout.leave_work()
    assert checkout.land("shared.txt", _BASE.replace("seven", "landed"))
    cleared = checkout.snapshots()
    log = shlex.quote(str(checkout.root / "landed.txt"))
    checkout.when("*update-ref\\ refs/ralph-reclaim*", f"echo line >> {log}")
    checkout.write("landed.txt", "a program writes here\n")

    assert not checkout.land("landed.txt", _BASE.replace("seven", "landed"))
    for _again in range(20):
        assert not checkout.land_again()

    assert len(checkout.text("landed.txt").splitlines()) == 22
    assert checkout.snapshots() == cleared
    assert len([line for line in checkout.warnings if "is not cleared" in line]) == 1


def test_the_message_comes_even_if_old_copies_cannot_be_listed(
    checkout: _Checkout, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask = git_command_queue.route_run_git

    def _slow(args: Sequence[str], **options: object) -> GitRunResult:
        if options["label"] == "auto-integrate:reclaim-list-refs":
            raise subprocess.TimeoutExpired("git", 1)
        return ask(args, **options)

    monkeypatch.setattr(git_command_queue, "route_run_git", _slow)
    checkout.leave_work()

    assert checkout.land("shared.txt", _BASE.replace("seven", "landed"))

    assert checkout.bring_back() == 0
    assert checkout.text("mine.txt") == "new\n"


def test_an_operation_started_meanwhile_keeps_its_index_and_the_copy_is_named(
    checkout: _Checkout,
) -> None:
    checkout.leave_work()
    head = checkout.git("rev-parse", "HEAD")
    started = shlex.quote(str(checkout.root / ".git" / "CHERRY_PICK_HEAD"))
    checkout.when("*update-ref\\ refs/ralph-reclaim*", f"echo {head} > {started}")

    assert not checkout.land("shared.txt", _BASE.replace("seven", "landed"))

    assert checkout.text("shared.txt") == checkout.text("staged.txt") == _MINE
    (snapshot,) = checkout.snapshots()
    assert len([line for line in checkout.warnings if snapshot in line]) == 1


def test_a_file_created_after_the_snapshot_stays(checkout: _Checkout) -> None:
    checkout.leave_work()
    fresh = shlex.quote(str(checkout.root / "fresh.txt"))
    checkout.when("*update-ref\\ refs/ralph-reclaim*", f"echo late > {fresh}")

    assert checkout.land("shared.txt", _BASE.replace("seven", "landed"))

    assert checkout.text("fresh.txt") == "late\n"
    assert checkout.git("status", "--porcelain") == "?? fresh.txt"


def test_a_repository_in_the_folder_stays(checkout: _Checkout) -> None:
    checkout.leave_work()
    inner = checkout.root / "tool"
    inner.mkdir()
    checkout.git("init", "-q", at=inner)
    checkout.write("work.txt", "inner\n", at=inner)
    checkout.git("add", "-A", at=inner)
    checkout.git(
        "-c", "user.name=T", "-c", "user.email=t@ralph.internal", "commit", "-qm", "x", at=inner
    )
    checkout.write("work.txt", "inner, edited\n", at=inner)

    assert checkout.land("shared.txt", _BASE.replace("seven", "landed"))

    assert checkout.text("tool/work.txt") == "inner, edited\n"
    assert (inner / ".git").is_dir()


def test_a_file_that_is_no_longer_tracked_is_saved_before_the_clearing(
    checkout: _Checkout,
) -> None:
    checkout.leave_work()
    checkout.git("rm", "-q", "--cached", "landed.txt")
    (checkout.root / ".git" / "info" / "exclude").write_text("landed.txt\n", encoding="utf-8")
    checkout.write("landed.txt", "private\n")

    assert checkout.land("shared.txt", _BASE.replace("seven", "landed"))

    (copy,) = (checkout.root / ".git" / "ralph-saved-files").glob("*/landed.txt")
    assert copy.read_text(encoding="utf-8") == "private\n"


def test_nothing_is_cleared_when_an_ignored_file_cannot_be_saved(checkout: _Checkout) -> None:
    checkout.leave_work()
    checkout.git("rm", "-q", "--cached", "landed.txt")
    (checkout.root / ".git" / "info" / "exclude").write_text("landed.txt\n", encoding="utf-8")
    checkout.write("landed.txt", "private\n")
    (checkout.root / ".git" / "ralph-saved-files").write_text("in the way", encoding="utf-8")
    before = checkout.git("status", "--porcelain")

    assert not checkout.land("shared.txt", _BASE.replace("seven", "landed"))

    assert checkout.text("landed.txt") == "private\n"
    assert checkout.git("status", "--porcelain") == before


def test_the_documentation_names_the_same_command() -> None:
    page = (_DOCS / "sphinx" / "configuration.md").read_text(encoding="utf-8")

    assert "cherry-pick --no-commit <snapshot-ref>" in page
    assert "restore --source=<snapshot-ref>" not in page
