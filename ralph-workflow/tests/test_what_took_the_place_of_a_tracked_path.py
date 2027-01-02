from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.pipeline.conflict_resolution import state_before_agent
from ralph.pipeline.conflict_resolution.state_before_agent import (
    put_back_unrequested,
    record_state_before_agent,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

pytestmark = pytest.mark.subprocess_e2e

_PUT = (
    "file",
    "link",
    "folder",
    "folder-with-ignored-file",
    "folder-with-repository",
    "hard-link",
    "nothing",
)
_STAYS = {
    "file": {"folder-with-ignored-file", "folder-with-repository"},
    "link": {"folder-with-ignored-file", "folder-with-repository"},
    "folder": set[str](),
}
_STAYS_IF_IGNORED = {
    "file": {"folder"},
    "link": {"folder"},
    "folder": {"file", "hard-link"},
}


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ("git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args),
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def _everything_at(place: Path) -> dict[str, bytes]:
    return {
        str(file.relative_to(place.parent)): (
            str(file.readlink()).encode() if file.is_symlink() else file.read_bytes()
        )
        for file in (place, *place.rglob("*"))
        if file.is_symlink() or file.is_file()
    }


def _remove(place: Path) -> None:
    if place.is_dir() and not place.is_symlink():
        shutil.rmtree(place)
    else:
        place.unlink()


def _track(place: Path, kind: str, outside: Path) -> None:
    if kind == "file":
        place.write_text("mine\n", encoding="utf-8")
    elif kind == "link":
        place.symlink_to(outside)
    else:
        (place / "deep").mkdir(parents=True)
        for name in ("one", "deep/two"):
            (place / name).write_text("mine\n", encoding="utf-8")


def _put(place: Path, what: str, outside: Path, repository: Path) -> None:
    _remove(place)
    if what == "file":
        place.write_text(f"work in {place.name}\n", encoding="utf-8")
    elif what == "link":
        place.symlink_to(outside / place.name)
    elif what == "hard-link":
        place.hardlink_to(outside / "theirs")
    elif what != "nothing":
        place.mkdir()
        (place / "work").write_text(f"work in {place.name}\n", encoding="utf-8")
    if what == "folder-with-ignored-file":
        (place / ".env").write_text(f"secret of {place.name}\n", encoding="utf-8")
    if what == "folder-with-repository":
        shutil.copytree(repository, place / "inner")


def _blob(content: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(content) + content, usedforsecurity=False).hexdigest()


def _kept(root: Path) -> dict[str, str]:
    ref = _git(root, "for-each-ref", "--format=%(refname)", "refs/ralph-kept/").strip()
    rows = (row.split("\t") for row in _git(root, "ls-tree", "-r", ref).splitlines())
    return {path.removeprefix("files/"): meta.split(" ")[2] for meta, path in rows}


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    folder = tmp_path / "outside"
    folder.mkdir()
    (folder / "theirs").write_text("theirs\n", encoding="utf-8")
    return folder


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    folder = tmp_path / "repository"
    folder.mkdir()
    _git(folder, "init", "--quiet")
    _git(folder, "commit", "--quiet", "--allow-empty", "-m", "theirs")
    return folder


@pytest.mark.parametrize("ignored", [False, True])
@pytest.mark.parametrize("kind", ["file", "link", "folder"])
def test_a_tracked_path_comes_back_or_what_took_its_place_stays_untouched(
    tmp_git_repo: Path, outside: Path, repository: Path, kind: str, ignored: bool
) -> None:
    for what in _PUT:
        _track(tmp_git_repo / what, kind, outside)
    _git(tmp_git_repo, "add", "--all")
    _git(tmp_git_repo, "commit", "--quiet", "-m", kind)
    rules = [".env", *(f"/{what}" for what in _PUT if ignored)]
    (tmp_git_repo / ".git/info/exclude").write_text("\n".join(rules) + "\n", encoding="utf-8")
    expected = {what: _everything_at(tmp_git_repo / what) for what in _PUT}
    before = record_state_before_agent(tmp_git_repo)
    assert before is not None
    for what in _PUT:
        _put(tmp_git_repo / what, what, outside, repository)
    theirs = {what: _everything_at(tmp_git_repo / what) for what in _PUT}

    told = put_back_unrequested(tmp_git_repo, before, set())

    assert told is not None
    stays = _STAYS[kind] | (_STAYS_IF_IGNORED[kind] if ignored else set())
    assert {path.split("/")[0] for path in told[2]} == stays
    assert stays.isdisjoint(path.split("/")[0] for path in told[0])
    now = {what: _everything_at(tmp_git_repo / what) for what in _PUT}
    assert {what: now[what] for what in stays} == {what: theirs[what] for what in stays}
    kept = _kept(tmp_git_repo)
    for what in {*_PUT} - stays:
        assert expected[what].items() <= now[what].items(), what
        assert now[what].items() <= expected[what].items() | theirs[what].items(), what
        gone = {path: text for path, text in theirs[what].items() if now[what].get(path) != text}
        assert {path: _blob(text) for path, text in gone.items()}.items() <= kept.items(), what
    stored = _git(tmp_git_repo, "cat-file", "--batch-all-objects", "--batch-check")
    assert _blob(b"secret of folder-with-ignored-file\n") not in stored
    assert _everything_at(outside) == {"outside/theirs": b"theirs\n"}


@pytest.mark.parametrize("ignored", [False, True])
def test_what_took_the_place_of_a_submodule_stays(
    tmp_git_repo: Path, outside: Path, repository: Path, ignored: bool
) -> None:
    puts = [what for what in _PUT if what != "link"]
    for what in puts:
        shutil.copytree(repository, tmp_git_repo / what)
    _git(tmp_git_repo, "-c", "advice.addEmbeddedRepo=false", "add", "--all")
    _git(tmp_git_repo, "commit", "--quiet", "-m", "submodules")
    rules = [".env", *(f"/{what}" for what in puts if ignored)]
    (tmp_git_repo / ".git/info/exclude").write_text("\n".join(rules) + "\n", encoding="utf-8")
    before = record_state_before_agent(tmp_git_repo)
    assert before is not None
    for what in puts:
        _put(tmp_git_repo / what, what, outside, repository)
    theirs = {what: _everything_at(tmp_git_repo / what) for what in puts}
    staged = _git(tmp_git_repo, "ls-files", "--stage")

    told = put_back_unrequested(tmp_git_repo, before, set())

    assert told == ([], [], ["file", "hard-link", "nothing"])
    assert {what: _everything_at(tmp_git_repo / what) for what in puts} == theirs
    assert _git(tmp_git_repo, "ls-files", "--stage") == staged
    assert _everything_at(outside) == {"outside/theirs": b"theirs\n"}


@pytest.mark.parametrize("ignored", [False, True])
def test_a_link_in_place_of_a_submodule_stays_and_ends_the_round(
    tmp_git_repo: Path, outside: Path, repository: Path, ignored: bool
) -> None:
    module = tmp_git_repo / "module"
    shutil.copytree(repository, module)
    _git(tmp_git_repo, "-c", "advice.addEmbeddedRepo=false", "add", "module")
    _git(tmp_git_repo, "commit", "--quiet", "-m", "submodule")
    (tmp_git_repo / ".git/info/exclude").write_text("module\n" * ignored, encoding="utf-8")
    before = record_state_before_agent(tmp_git_repo)
    assert before is not None
    shutil.rmtree(module)
    module.symlink_to(outside)

    told = put_back_unrequested(tmp_git_repo, before, set())

    assert told is None or told[2] == ["module"]
    assert module.readlink() == outside
    assert _everything_at(outside) == {"outside/theirs": b"theirs\n"}


@pytest.fixture
def tracked(tmp_git_repo: Path) -> Path:
    for name in ("one", "data/module-side", "data/deep/two"):
        (tmp_git_repo / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_git_repo / name).write_text("mine\n", encoding="utf-8")
    _git(tmp_git_repo, "add", "--all")
    _git(tmp_git_repo, "commit", "--quiet", "-m", "tracked")
    return tmp_git_repo


@pytest.mark.parametrize("edited", [False, True])
def test_a_file_written_after_its_place_was_emptied_is_not_overwritten(
    tracked: Path, monkeypatch: pytest.MonkeyPatch, edited: bool
) -> None:
    place = tracked / "one"
    if edited:
        place.write_text("mine, newer\n", encoding="utf-8")
    before = record_state_before_agent(tracked)
    assert before is not None
    place.write_text("stray\n", encoding="utf-8")
    unlink = type(place).unlink

    def _unlink_while_another_program_writes(path: Path, missing_ok: bool = False) -> None:
        unlink(path, missing_ok=missing_ok)
        if path == place:
            path.write_text("late\n", encoding="utf-8")

    monkeypatch.setattr(type(place), "unlink", _unlink_while_another_program_writes)

    told = put_back_unrequested(tracked, before, set())

    assert told is None or told[2] == ["one"]
    assert place.read_text(encoding="utf-8") == "late\n"


def test_a_folder_that_stood_there_before_does_not_cost_the_new_file(tracked: Path) -> None:
    (tracked / "one").unlink()
    (tracked / "one").mkdir()
    (tracked / "one/notes").write_text("notes\n", encoding="utf-8")
    before = record_state_before_agent(tracked)
    assert before is not None
    _remove(tracked / "one")
    (tracked / "one").write_text("work\n", encoding="utf-8")

    told = put_back_unrequested(tracked, before, set())

    assert told is not None
    assert "one" in told[2]
    assert (tracked / "one").read_text(encoding="utf-8") == "work\n"


def test_a_pipe_in_place_of_a_file_stays(tracked: Path) -> None:
    before = record_state_before_agent(tracked)
    assert before is not None
    (tracked / "one").unlink()
    os.mkfifo(tracked / "one")

    told = put_back_unrequested(tracked, before, set())

    assert told == ([], [], ["one"])
    assert (tracked / "one").is_fifo()


@pytest.mark.parametrize("vanished", [False, True])
def test_a_file_another_program_changed_meanwhile_keeps_its_mode_or_stays_away(
    tracked: Path, monkeypatch: pytest.MonkeyPatch, vanished: bool
) -> None:
    keep = state_before_agent.keep_versions
    place = tracked / "one"

    def _keep_while_another_program_works(
        root: Path,
        kept_as: str,
        parts: Mapping[str, Mapping[str, tuple[str, str]]],
        *,
        message: str,
    ) -> str:
        ref = keep(root, kept_as, parts, message=message)
        if vanished:
            place.unlink()
        else:
            place.chmod(0o600)
        return ref

    before = record_state_before_agent(tracked)
    assert before is not None
    place.write_text("stray\n", encoding="utf-8")
    monkeypatch.setattr(state_before_agent, "keep_versions", _keep_while_another_program_works)

    assert put_back_unrequested(tracked, before, set()) == ([], [], ["one"])

    assert place.exists() is not vanished
    assert vanished or place.stat().st_mode & 0o777 == 0o600


def test_no_command_for_a_folder_of_which_only_the_index_knew(tracked: Path) -> None:
    before = record_state_before_agent(tracked)
    assert before is not None
    (tracked / "one").unlink()
    (tracked / "one").mkdir()
    (tracked / "one/new").write_text("new\n", encoding="utf-8")
    _git(tracked, "add", "one/new")
    _remove(tracked / "one")
    said: list[str] = []

    sink = logger.add(said.append, level="WARNING")
    try:
        told = put_back_unrequested(tracked, before, set())
    finally:
        logger.remove(sink)

    assert told is not None
    assert told[1:] == ([], [])
    assert (tracked / "one").read_text(encoding="utf-8") == "mine\n"
    assert "the folder 'one'" not in "".join(said)


def test_the_outermost_link_is_what_stands_in_the_way(tracked: Path, outside: Path) -> None:
    (outside / "deep").write_text("theirs\n", encoding="utf-8")
    before = record_state_before_agent(tracked)
    assert before is not None
    expected = _everything_at(tracked / "data")
    _remove(tracked / "data")
    (tracked / "data").symlink_to(outside)

    told = put_back_unrequested(tracked, before, set())

    assert told is not None
    assert told[1:] == ([], [])
    assert _everything_at(tracked / "data") == expected
    assert (outside / "deep").read_text(encoding="utf-8") == "theirs\n"


def test_a_submodule_behind_a_link_keeps_its_head(tracked: Path, repository: Path) -> None:
    module = tracked / "data/module"
    shutil.copytree(repository, module)
    _git(tracked, "-c", "advice.addEmbeddedRepo=false", "add", "data/module")
    _git(tracked, "commit", "--quiet", "-m", "submodule")
    before = record_state_before_agent(tracked)
    assert before is not None
    theirs = tracked.parent / "theirs"
    (tracked / "data").rename(theirs)
    (tracked / "data").symlink_to(theirs)
    _git(theirs / "module", "commit", "--quiet", "--allow-empty", "-m", "two")
    tip = _git(theirs / "module", "rev-parse", "HEAD")

    put_back_unrequested(tracked, before, set())

    assert _git(theirs / "module", "rev-parse", "HEAD") == tip


@pytest.mark.parametrize("empty", [False, True])
def test_a_submodule_with_no_usable_git_never_moves_the_project(
    tracked: Path, repository: Path, empty: bool
) -> None:
    module = tracked / "module"
    shutil.copytree(repository, module)
    _git(tracked, "-c", "advice.addEmbeddedRepo=false", "add", "module")
    _git(tracked, "commit", "--quiet", "-m", "submodule")
    first = _git(tracked, "rev-parse", "HEAD~1").strip()
    branch = _git(tracked, "symbolic-ref", "HEAD")
    before = record_state_before_agent(tracked)
    assert before is not None
    shutil.rmtree(module / ".git")
    if empty:
        (module / ".git").mkdir()

    told = put_back_unrequested(
        tracked, replace(before, edited={"module": ("160000", first)}), set()
    )

    assert told is None if empty else told == ([], [], ["module"])
    assert _git(tracked, "symbolic-ref", "HEAD") == branch
