from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.project_policy.development_set_aside import (
    development_work_set_aside,
    warn_of_work_left_in_a_stash,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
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
