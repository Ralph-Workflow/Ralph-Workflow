from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.project_policy import development_set_aside
from ralph.project_policy.development_set_aside import (
    development_work_set_aside,
    warn_of_work_left_in_a_stash,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from pathlib import Path

pytestmark = pytest.mark.subprocess_e2e

_OLD_MESSAGE = "ralph: development work set aside while a policy round lands"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ("git", *args), cwd=root, check=True, capture_output=True, text=True
    ).stdout


def _status(root: Path) -> str:
    return _git(root, "status", "--porcelain", "--untracked-files=all")


@pytest.fixture
def shown() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(str(message)), level="WARNING")
    yield lines
    logger.remove(sink)


@pytest.fixture
def at_work(tmp_git_repo: Path) -> Path:
    root = tmp_git_repo
    for name in ("app.txt", "old.txt", "index.txt"):
        (root / name).write_text("one\n", encoding="utf-8")
    _git(root, "add", "--all")
    _git(root, "commit", "--quiet", "-m", "app")
    (root / "index.txt").write_text("staged only\n", encoding="utf-8")
    _git(root, "add", "index.txt")
    (root / "index.txt").write_text("one\n", encoding="utf-8")
    (root / "app.txt").write_text("development\n", encoding="utf-8")
    (root / "old.txt").unlink()
    (root / "new.txt").write_text("new\n", encoding="utf-8")
    (root / "link").symlink_to("nowhere")
    return root


def _other_worktree(root: Path) -> Path:
    other = root.with_name("other")
    _git(root, "worktree", "add", "--quiet", "--detach", str(other))
    return other


def _land(root: Path, name: str, text: str) -> None:
    (root / name).write_text(text, encoding="utf-8")
    _git(root, "add", name)
    _git(root, "commit", "--quiet", "-m", "landed")


def _run_the_named_command(message: str, root: Path) -> Path:
    command = message.partition("run: ")[2].splitlines()[0]
    subprocess.run(("sh", "-c", command), check=True, capture_output=True)
    sha = _git(root, "stash", "list", "--format=%H").split()[0]
    return root.with_name(f"{root.name}-set-aside-{sha[:9]}")


def test_everything_comes_back_after_a_landing(at_work: Path, shown: list[str]) -> None:
    before = _status(at_work)

    with development_work_set_aside(at_work):
        assert _git(at_work, "stash", "list").strip().endswith(f"in {at_work}")
        _land(at_work, "other.txt", "landed\n")

    assert _status(at_work) == before
    assert _git(at_work, "show", ":index.txt") == "staged only\n"
    assert _git(at_work, "stash", "list") == ""
    assert shown == []


def test_work_that_conflicts_stays_in_the_stash_and_the_named_command_gets_it(
    at_work: Path, shown: list[str]
) -> None:
    before = _status(at_work)
    with development_work_set_aside(at_work):
        _land(at_work, "app.txt", "landed\n")

    folder = _run_the_named_command("".join(shown), at_work)

    assert _status(folder) == before
    assert (folder / "app.txt").read_text(encoding="utf-8") == "development\n"
    assert (folder / "new.txt").read_text(encoding="utf-8") == "new\n"
    assert _git(folder, "show", ":index.txt") == "staged only\n"


def test_the_stash_stays_when_staged_content_could_not_be_put_back(
    at_work: Path, shown: list[str]
) -> None:
    with development_work_set_aside(at_work):
        _land(at_work, "index.txt", "landed\n")

    assert (at_work / "app.txt").read_text(encoding="utf-8") == "development\n"
    assert _git(at_work, "stash", "list") != ""
    assert "index.txt" in "".join(shown)


@pytest.mark.parametrize(("place", "warned"), [("", True), ("mine", True), ("other", False)])
def test_a_start_names_work_that_is_still_in_a_stash(
    at_work: Path, shown: list[str], place: str, warned: bool
) -> None:
    where = {"": "", "mine": f" (1 1.0 1 x) in {at_work}", "other": " (1 1.0 1 x) in /elsewhere"}
    _git(at_work, "stash", "push", "--include-untracked", "-m", _OLD_MESSAGE + where[place])
    before = _status(at_work)

    warn_of_work_left_in_a_stash(at_work)

    assert _status(at_work) == before
    assert _git(at_work, "stash", "list") != ""
    assert bool(shown) is warned
    if warned:
        assert (_run_the_named_command("".join(shown), at_work) / "new.txt").is_file()


def _removes_the_stash(message: str, root: Path) -> None:
    lookup, drop = message.partition("Once you have everything")[2].split("`")[1:4:2]
    listed = subprocess.run(("sh", "-c", lookup), check=True, capture_output=True, text=True)
    subprocess.run(("sh", "-c", f"{drop} {listed.stdout.split()[0]}"), check=True)
    assert _git(root, "stash", "list") == ""


def test_the_warning_says_how_to_remove_the_stash(at_work: Path, shown: list[str]) -> None:
    _git(at_work, "stash", "push", "--include-untracked", "-m", _OLD_MESSAGE)

    warn_of_work_left_in_a_stash(at_work)

    _removes_the_stash("".join(shown), at_work)


@pytest.mark.parametrize("busy", [1, 9])
def test_another_worktrees_stash_at_the_drop_is_kept_and_the_drop_repeated(
    at_work: Path, shown: list[str], monkeypatch: pytest.MonkeyPatch, busy: int
) -> None:
    other = _other_worktree(at_work)
    pushed: list[str] = []
    really_run = development_set_aside.run_git

    def _run(args: Sequence[str], **options: object) -> object:
        if tuple(args[:2]) == ("stash", "drop") and len(pushed) < busy:
            (other / "app.txt").write_text(f"theirs {len(pushed)}\n", encoding="utf-8")
            _git(other, "stash", "push", "--quiet", "-m", f"theirs {len(pushed)}")
            pushed.append("theirs")
        return really_run(args, **options)

    monkeypatch.setattr(development_set_aside, "run_git", _run)

    with development_work_set_aside(at_work):
        _land(at_work, "other.txt", "landed\n")

    listed = _git(at_work, "stash", "list", "--format=%gs")
    assert listed.count("theirs") == len(pushed)
    assert (_OLD_MESSAGE in listed) is (busy > 1)
    assert bool(shown) is (busy > 1)


def test_work_that_is_back_after_a_failed_apply_raises_no_alarm(
    at_work: Path, shown: list[str]
) -> None:
    _git(at_work, "rm", "--quiet", "--cached", "old.txt")
    _git(at_work, "checkout", "--quiet", "HEAD", "--", "old.txt")
    _git(at_work, "rm", "--quiet", "--cached", "old.txt")
    before = _status(at_work)

    with development_work_set_aside(at_work):
        _land(at_work, "other.txt", "landed\n")

    assert (at_work / "old.txt").read_text(encoding="utf-8") == "one\n"
    assert _status(at_work) == before
    assert _git(at_work, "stash", "list") == ""
    assert shown == []


def test_a_file_in_the_way_is_named_and_nothing_is_dropped(at_work: Path, shown: list[str]) -> None:
    with development_work_set_aside(at_work):
        (at_work / "new.txt").write_text("in the way\n", encoding="utf-8")

    assert (at_work / "new.txt").read_text(encoding="utf-8") == "in the way\n"
    assert _git(at_work, "stash", "list") != ""
    assert "new.txt" in "".join(shown)


def test_many_new_files_are_confirmed_with_few_git_calls(
    at_work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(40):
        (at_work / f"new {number}.txt").write_text(f"{number}\n", encoding="utf-8")
    calls: list[object] = []
    really_run = development_set_aside.run_git

    def _run(args: Sequence[str], **options: object) -> object:
        calls.append(args)
        return really_run(args, **options)

    monkeypatch.setattr(development_set_aside, "run_git", _run)

    with development_work_set_aside(at_work):
        _land(at_work, "other.txt", "landed\n")

    assert _git(at_work, "stash", "list") == ""
    assert len(calls) < 40


def test_a_landed_file_without_the_executable_bit_is_not_taken_for_the_saved_one(
    at_work: Path, shown: list[str]
) -> None:
    (at_work / "run.sh").write_text("run\n", encoding="utf-8")
    (at_work / "run.sh").chmod(0o755)

    with development_work_set_aside(at_work):
        _land(at_work, "run.sh", "run\n")

    assert _git(at_work, "stash", "list") != ""
    assert "run.sh" in "".join(shown)


def test_unusual_file_names_are_confirmed(at_work: Path, shown: list[str]) -> None:
    names = ('"half', '"both"', "two\nlines", " spaces ", "\u00fc")
    for name in names:
        (at_work / name).write_text("new\n", encoding="utf-8")

    with development_work_set_aside(at_work):
        _land(at_work, "other.txt", "landed\n")

    assert all((at_work / name).is_file() for name in names)
    assert _git(at_work, "stash", "list") == ""
    assert shown == []
