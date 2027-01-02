from __future__ import annotations

import os
import shutil
import subprocess
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.pipeline.auto_integrate_resolve import endpoint_merge_with_resolution
from ralph.pipeline.conflict_resolution import state_before_agent
from ralph.pipeline.conflict_resolution.rebase_loop import RebaseStop, resolve_rebase_in_progress
from ralph.pipeline.conflict_resolution.state_before_agent import (
    put_back_unrequested,
    record_state_before_agent,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

pytestmark = pytest.mark.subprocess_e2e

_IDENTITY = ("-c", "user.name=Test", "-c", "user.email=test@example.com")


def _git(root: Path, *args: str, ok: bool = True) -> str:
    done = subprocess.run(
        ("git", *_IDENTITY, *args), cwd=root, check=False, capture_output=True, text=True
    )
    assert done.returncode == 0 or not ok, done.stderr
    return done.stdout


@pytest.fixture
def project(tmp_git_repo: Path) -> Path:
    (tmp_git_repo / "conflict").write_text("base\n", encoding="utf-8")
    _git(tmp_git_repo, "add", "conflict")
    _git(tmp_git_repo, "commit", "--quiet", "-m", "base")
    return tmp_git_repo


@pytest.fixture
def paused(project: Path) -> Path:
    for branch, start in (("work", "HEAD"), ("target", "HEAD~1")):
        _git(project, "checkout", "--quiet", "-b", branch, start)
        (project / "conflict").write_text(f"{branch}\n", encoding="utf-8")
        _git(project, "commit", "--quiet", "-am", branch)
    _git(project, "checkout", "--quiet", "work")
    _git(project, "rebase", "target", ok=False)
    return project


def _state(root: Path) -> tuple[str, str]:
    return _git(root, "ls-files", "-s", "-v"), _git(root, "status", "--porcelain")


def _kept(root: Path) -> str:
    return _git(root, "for-each-ref", "--format=%(refname)", "refs/ralph-kept/").strip()


def _solve(root: Path) -> None:
    (root / "conflict").write_text("both\n", encoding="utf-8")


@pytest.fixture
def outside(project: Path) -> Path:
    folder = project.parent / "outside"
    (folder / "deep").mkdir(parents=True)
    for name in ("one", "two", "deep/one"):
        (folder / name).write_text("theirs\n", encoding="utf-8")
        (folder / name).chmod(0o640)
    (project / "data/deep").mkdir(parents=True)
    for name in ("one", "two", "gone", "deep/one"):
        (project / "data" / name).write_text("mine\n", encoding="utf-8")
    (project / "link").symlink_to(folder)
    _git(project, "add", "data", "link")
    _git(project, "commit", "--quiet", "-m", "data")
    return folder


def _files_in(folder: Path) -> dict[str, tuple[str, int]]:
    files = (file for file in folder.rglob("*") if file.is_file())
    return {
        str(file.relative_to(folder)): (file.read_text(encoding="utf-8"), file.stat().st_mode)
        for file in files
    }


def _knows(root: Path, text: str) -> bool:
    (root / ".git/text").write_text(text, encoding="utf-8")
    blob = _git(root, "hash-object", ".git/text").strip()
    return blob in _git(root, "cat-file", "--batch-all-objects", "--batch-check")


@pytest.mark.parametrize(
    ("place", "target", "ignored", "add"),
    [
        ("data", "outside", False, ()),
        ("data", "outside", True, ()),
        ("data", "outside", True, ("--update",)),
        ("data", "outside", False, ("--update",)),
        ("data/deep", "outside", False, ("--all", "--force")),
        ("data/deep", "data", False, ("--update",)),
        ("data", "nowhere", True, ("--all", "--force")),
    ],
)
def test_a_folder_that_became_a_link_comes_back_and_nothing_behind_the_link_changes(
    project: Path, outside: Path, place: str, target: str, ignored: bool, add: tuple[str, ...]
) -> None:
    if ignored:
        (project / ".git/info/exclude").write_text(f"{place}\n", encoding="utf-8")
    (project / place / "one").write_text("mine, newer\n", encoding="utf-8")
    (project / "data/two").chmod(0o600)
    (project / "data/gone").unlink()
    (outside / "gone").write_text("theirs\n", encoding="utf-8")
    expected = _state(project), _files_in(project / "data")
    theirs = _files_in(outside)
    before = record_state_before_agent(project)
    assert before is not None
    link = {"outside": outside, "data": project / "data", "nowhere": project / "nowhere"}[target]
    shutil.rmtree(project / place)
    (project / place).symlink_to(link)
    if add:
        _git(project, "add", *add, "data")

    told = put_back_unrequested(project, before, set())

    assert told is not None
    assert told[1:] == ([], [])
    assert _files_in(outside) == theirs
    assert (_state(project), _files_in(project / "data")) == expected
    assert _git(project, "show", f"{_kept(project)}:files/{place}") == str(link)
    assert not _knows(project, "theirs\n")


@pytest.mark.parametrize("target", ["outside", "data"])
def test_a_rebase_goes_on_after_the_agent_put_a_link_in_place_of_a_folder(
    outside: Path, paused: Path, target: str
) -> None:
    mine, theirs = _files_in(paused / "data"), _files_in(outside)

    def _resolve(root: Path, _target: str, _stop: RebaseStop) -> bool:
        shutil.rmtree(root / "data/deep")
        (root / "data/deep").symlink_to(outside if target == "outside" else root / "data")
        _git(root, "add", "--update", "data")
        _solve(root)
        return True

    assert resolve_rebase_in_progress(paused, "target", _resolve) is True

    assert _git(paused, "diff", "--name-only", "target", "HEAD") == "conflict\n"
    assert (_files_in(paused / "data"), _files_in(outside)) == (mine, theirs)


def test_a_merge_does_not_follow_a_link_either(project: Path, outside: Path) -> None:
    _git(project, "config", "user.name", "Test")
    _git(project, "config", "user.email", "test@example.com")
    for branch, start in (("work", "HEAD"), ("target", "HEAD~1")):
        _git(project, "checkout", "--quiet", "-b", branch, start)
        (project / "conflict").write_text(f"{branch}\n", encoding="utf-8")
        _git(project, "commit", "--quiet", "-am", branch)
    _git(project, "checkout", "--quiet", "work")
    mine, theirs = _files_in(project / "data"), _files_in(outside)

    def _resolve(root: Path, _target: str) -> bool:
        shutil.rmtree(root / "data")
        (root / "data").symlink_to(outside)
        _git(root, "add", "--all", "data")
        _solve(root)
        return True

    merged = endpoint_merge_with_resolution(project, "target", _resolve)

    assert merged is not None
    assert merged.outcome == "success", merged
    assert _git(project, "diff", "--name-only", "HEAD^1", "HEAD") == "conflict\n"
    assert (_files_in(project / "data"), _files_in(outside)) == (mine, theirs)


@pytest.mark.parametrize("obstacle", ["", "disk", "ignored"])
def test_a_folder_in_place_of_a_link_is_saved_first_or_stays(
    outside: Path, paused: Path, monkeypatch: pytest.MonkeyPatch, obstacle: str
) -> None:
    def _full_disk(*_given: object, **_named: object) -> str:
        raise OSError("no space left")

    def _resolve(root: Path, _target: str, _stop: RebaseStop) -> bool:
        (root / "link").unlink()
        (root / "link/deep").mkdir(parents=True)
        (root / "link/deep/one").write_text("hours of work\n", encoding="utf-8")
        if obstacle == "ignored":
            (root / "link/.env").write_text("secret\n", encoding="utf-8")
        _solve(root)
        return True

    (paused / ".git/info/exclude").write_text(".env\n", encoding="utf-8")
    theirs = _files_in(outside)
    head = _git(paused, "rev-parse", "HEAD")
    if obstacle == "disk":
        monkeypatch.setattr(state_before_agent, "keep_versions", _full_disk)

    assert resolve_rebase_in_progress(paused, "target", _resolve) is not bool(obstacle)

    assert _files_in(outside) == theirs
    assert (_git(paused, "rev-parse", "HEAD") == head) is bool(obstacle)
    assert (paused / "link").is_symlink() is not bool(obstacle)
    if obstacle:
        assert (paused / "link/deep/one").read_text(encoding="utf-8") == "hours of work\n"
    else:
        saved = _git(paused, "show", f"{_kept(paused)}:files/link/deep/one")
        assert saved == "hours of work\n"
    if obstacle == "ignored":
        assert (paused / "link/.env").read_text(encoding="utf-8") == "secret\n"


def _replace_the_link(root: Path) -> Path:
    folder = root / "link"
    folder.unlink()
    (folder / "deep").mkdir(parents=True)
    (folder / "deep/one").write_text("hours of work\n", encoding="utf-8")
    return folder


def _everything_in(folder: Path) -> dict[str, tuple[int, bytes]]:
    return {
        str(file.relative_to(folder)): (
            file.lstat().st_mode & 0o777,
            str(file.readlink()).encode() if file.is_symlink() else file.read_bytes(),
        )
        for file in folder.rglob("*")
        if file.is_symlink() or file.is_file()
    }


def test_a_saved_folder_comes_back_complete_with_the_command_from_the_message(
    project: Path, outside: Path
) -> None:
    before = record_state_before_agent(project)
    assert before is not None
    folder = _replace_the_link(project)
    (folder / "it's a name").write_bytes(b"one\r\n\xff")
    (folder / "empty").touch()
    (folder / "run").write_text("#!/bin/sh\n", encoding="utf-8")
    (folder / "private").write_text("quiet\n", encoding="utf-8")
    for name, mode in (("run", 0o755), ("private", 0o600)):
        (folder / name).chmod(mode)
    (folder / "to a file").symlink_to("deep/one")
    (folder / "to a folder").symlink_to("deep")
    (folder / "void").mkdir()
    expected = _everything_in(folder)
    said: list[str] = []

    sink = logger.add(said.append, level="WARNING", format="{message}")
    try:
        told = put_back_unrequested(project, before, set())
    finally:
        logger.remove(sink)

    assert told is not None
    assert told[1:] == ([], [])
    assert (project / "link").readlink() == outside
    (message,) = [line for line in said if "the folder 'link'" in line]
    assert "empty folders in it are not" in message
    assert "can change line endings" in message
    done = subprocess.run(
        ("sh", "-c", message.split("`")[1]), cwd=project.parent, check=False, capture_output=True
    )
    assert done.returncode == 0, done.stderr
    assert "mode 0600: link/private" in _git(project, "log", "-1", "--format=%B", _kept(project))
    (project / "link.saved/private").chmod(0o600)
    assert _everything_in(project / "link.saved") == expected
    assert _git(project, "status", "--porcelain") == "?? link.saved/\n"


@pytest.mark.parametrize("place", ["link", "link/inner"])
def test_a_folder_with_a_git_repository_stays_complete(
    project: Path, outside: Path, place: str
) -> None:
    before = record_state_before_agent(project)
    assert before is not None
    folder = _replace_the_link(project)
    (project / place).mkdir(exist_ok=True)
    _git(project / place, "init", "--quiet")
    _git(project / place, "commit", "--quiet", "--allow-empty", "-m", "theirs")
    expected = _everything_in(folder)

    told = put_back_unrequested(project, before, set())

    assert told is not None
    assert "link" in told[2]
    assert _everything_in(folder) == expected
    assert outside.is_dir()


@pytest.mark.parametrize("name", ["link/deep/one", "link/late", "stray", "data/one"])
def test_what_changes_after_it_was_kept_is_not_removed(
    project: Path, outside: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    keep = state_before_agent.keep_versions

    def _keep_while_another_program_writes(
        root: Path,
        kept_as: str,
        parts: Mapping[str, Mapping[str, tuple[str, str]]],
        *,
        message: str,
    ) -> str:
        ref = keep(root, kept_as, parts, message=message)
        (project / name).write_text("written at the last moment\n", encoding="utf-8")
        return ref

    before = record_state_before_agent(project)
    assert before is not None
    folder = _replace_the_link(project)
    for stray in ("stray", "data/one"):
        (project / stray).write_text("stray\n", encoding="utf-8")
    monkeypatch.setattr(state_before_agent, "keep_versions", _keep_while_another_program_writes)

    told = put_back_unrequested(project, before, set())

    assert told is not None
    assert told[2] == ["link" if name.startswith("link") else name]
    assert (project / name).read_text(encoding="utf-8") == "written at the last moment\n"
    assert folder.is_symlink() is not name.startswith("link")
    assert outside.is_dir()
    if name == "link/late":
        assert (folder / "deep/one").read_text(encoding="utf-8") == "hours of work\n"


def test_a_change_that_keeps_size_and_time_is_not_removed(
    project: Path, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keep = state_before_agent.keep_versions
    stray = project / "stray"

    def _keep_while_another_program_writes(
        root: Path,
        kept_as: str,
        parts: Mapping[str, Mapping[str, tuple[str, str]]],
        *,
        message: str,
    ) -> str:
        ref = keep(root, kept_as, parts, message=message)
        was = stray.stat()
        stray.write_text("newer\n", encoding="utf-8")
        os.utime(stray, ns=(was.st_atime_ns, was.st_mtime_ns))
        return ref

    before = record_state_before_agent(project)
    assert before is not None
    stray.write_text("older\n", encoding="utf-8")
    monkeypatch.setattr(state_before_agent, "keep_versions", _keep_while_another_program_writes)

    told = put_back_unrequested(project, before, set())

    assert told == ([], [], ["stray"])
    assert stray.read_text(encoding="utf-8") == "newer\n"
    assert outside.is_dir()


def test_several_names_of_one_file_are_all_removed(project: Path, outside: Path) -> None:
    before = record_state_before_agent(project)
    assert before is not None
    expected = _state(project)
    folder = _replace_the_link(project)
    for name in ("second", "third"):
        (folder / name).hardlink_to(folder / "deep/one")

    told = put_back_unrequested(project, before, set())

    assert told is not None
    assert told[1:] == ([], [])
    assert _state(project) == expected
    assert (project / "link").readlink() == outside


@pytest.mark.parametrize("edited", [True, False])
def test_a_file_that_appears_while_the_folder_is_removed_stays(
    project: Path, outside: Path, monkeypatch: pytest.MonkeyPatch, edited: bool
) -> None:
    if edited:
        (project / "link").unlink()
        (project / "link").symlink_to(project / "data")
    before = record_state_before_agent(project)
    assert before is not None
    folder = _replace_the_link(project)
    unlink = type(project).unlink

    def _unlink_while_another_program_writes(path: Path, missing_ok: bool = False) -> None:
        unlink(path, missing_ok=missing_ok)
        if path == folder / "deep/one":
            (folder / "late").write_text("written at the last moment\n", encoding="utf-8")

    monkeypatch.setattr(type(project), "unlink", _unlink_while_another_program_writes)

    told = put_back_unrequested(project, before, set())

    assert told is not None
    assert told[2] == ["link"]
    assert (folder / "late").read_text(encoding="utf-8") == "written at the last moment\n"
    assert outside.is_dir()


@pytest.mark.parametrize("ignored", [True, False])
def test_a_file_in_place_of_a_folder_is_kept_first_or_stays(
    project: Path, outside: Path, ignored: bool
) -> None:
    (project / ".git/info/exclude").write_text("data\n" * ignored, encoding="utf-8")
    said: list[str] = []
    expected = _state(project), _files_in(project / "data")
    before = record_state_before_agent(project)
    assert before is not None
    shutil.rmtree(project / "data")
    (project / "data").write_text("hours of work\n", encoding="utf-8")

    sink = logger.add(said.append, level="WARNING")
    try:
        told = put_back_unrequested(project, before, set())
    finally:
        logger.remove(sink)

    assert told is not None
    assert outside.is_dir()
    if ignored:
        assert told[0] == []
        assert "data/one" in told[2]
        assert (project / "data").read_text(encoding="utf-8") == "hours of work\n"
        assert "not put back: data." in "".join(said)
        assert not _knows(project, "hours of work\n")
    else:
        assert told[1:] == ([], [])
        assert (_state(project), _files_in(project / "data")) == expected
        assert _git(project, "show", f"{_kept(project)}:files/data") == "hours of work\n"


def test_a_hard_link_to_a_file_outside_does_not_change_that_file(
    project: Path, outside: Path
) -> None:
    (project / "data/one").write_text("mine, newer\n", encoding="utf-8")
    (project / "data/two").chmod(0o600)
    (outside / "two").write_text("mine\n", encoding="utf-8")
    theirs = _files_in(outside)
    expected = _files_in(project / "data")
    before = record_state_before_agent(project)
    assert before is not None
    for name in ("one", "two"):
        (project / "data" / name).unlink()
        (project / "data" / name).hardlink_to(outside / name)

    told = put_back_unrequested(project, before, set())

    assert told is not None
    assert told[1:] == ([], [])
    assert _files_in(outside) == theirs
    assert _files_in(project / "data") == expected
    assert _git(project, "status", "--porcelain") == " M data/one\n"


def test_an_ignored_link_to_a_link_goes_and_is_saved(project: Path, outside: Path) -> None:
    (project / ".git/info/exclude").write_text("data\n", encoding="utf-8")
    shutil.rmtree(outside / "deep")
    (outside / "deep").symlink_to(outside)
    theirs = _files_in(outside)
    expected = _state(project), _files_in(project / "data")
    way = project.parent / "way"
    way.symlink_to(project)
    before = record_state_before_agent(way)
    assert before is not None
    shutil.rmtree(project / "data")
    (project / "data").symlink_to(outside)
    _git(project, "add", "--update", "data")

    told = put_back_unrequested(way, before, set())

    assert told is not None
    assert told[1:] == ([], [])
    assert (_state(project), _files_in(project / "data")) == expected
    assert (outside / "deep").is_symlink()
    assert _files_in(outside) == theirs
    assert _git(project, "show", f"{_kept(project)}:files/data") == str(outside)


@pytest.mark.parametrize("linked", [True, False])
def test_a_link_or_file_that_appears_after_the_versions_were_kept_stays(
    project: Path, outside: Path, monkeypatch: pytest.MonkeyPatch, linked: bool
) -> None:
    keep = state_before_agent.keep_versions

    def _keep_while_another_program_writes(
        root: Path, name: str, parts: Mapping[str, Mapping[str, tuple[str, str]]], *, message: str
    ) -> str:
        ref = keep(root, name, parts, message=message)
        shutil.rmtree(project / "data")
        if linked:
            (project / "data").symlink_to(outside)
        else:
            (project / "data").write_text("late\n", encoding="utf-8")
        return ref

    (project / "data/one").write_text("mine, newer\n", encoding="utf-8")
    (project / "data/gone").unlink()
    for name in ("new", "gone"):
        (outside / name).write_text("theirs\n", encoding="utf-8")
    theirs = _files_in(outside)
    before = record_state_before_agent(project)
    assert before is not None
    for name in ("one", "new", "gone"):
        (project / "data" / name).write_text("stray\n", encoding="utf-8")
    (project / "data/two").chmod(0o600)
    monkeypatch.setattr(state_before_agent, "keep_versions", _keep_while_another_program_writes)

    told = put_back_unrequested(project, before, set())

    assert told is not None
    assert "data/one" in told[2]
    assert _files_in(outside) == theirs
    assert (project / "data").is_symlink() is linked
    assert linked or (project / "data").read_text(encoding="utf-8") == "late\n"
    for name in ("one", "new", "gone"):
        assert _git(project, "show", f"{_kept(project)}:files/data/{name}") == "stray\n"


def test_the_repository_behind_a_link_keeps_its_head(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keep = state_before_agent.keep_versions
    theirs = project.parent / "theirs"

    def _keep_while_another_program_writes(
        root: Path, name: str, parts: Mapping[str, Mapping[str, tuple[str, str]]], *, message: str
    ) -> str:
        ref = keep(root, name, parts, message=message)
        (project / "module").rename(theirs)
        (project / "module").symlink_to(theirs)
        return ref

    module = project / "module"
    module.mkdir()
    _git(module, "init", "--quiet")
    _git(module, "commit", "--quiet", "--allow-empty", "-m", "one")
    _git(project, "-c", "advice.addEmbeddedRepo=false", "add", "module")
    _git(project, "commit", "--quiet", "-m", "module")
    before = record_state_before_agent(project)
    assert before is not None
    _git(module, "commit", "--quiet", "--allow-empty", "-m", "two")
    tip = _git(module, "rev-parse", "HEAD").strip()
    monkeypatch.setattr(state_before_agent, "keep_versions", _keep_while_another_program_writes)

    assert put_back_unrequested(project, before, set()) is None

    assert _git(theirs, "rev-parse", "HEAD").strip() == tip


def test_a_link_that_is_part_of_the_conflict_keeps_its_folder_from_coming_back(
    project: Path, outside: Path
) -> None:
    before = record_state_before_agent(project)
    assert before is not None
    theirs = _files_in(outside)
    shutil.rmtree(project / "data/deep")
    (project / "data/deep").symlink_to(outside)

    told = put_back_unrequested(project, before, {"data/deep"})

    assert told == ([], [], ["data/deep/one"])
    assert (project / "data/deep").is_symlink()
    assert _files_in(outside) == theirs


@pytest.mark.parametrize("staged", [False, True])
def test_files_behind_an_existing_link_are_left_alone(
    project: Path, outside: Path, staged: bool
) -> None:
    (project / "data/way").symlink_to(outside / "deep")
    _git(project, "add", "data/way")
    _git(project, "commit", "--quiet", "-m", "way")
    expected = _state(project)
    before = record_state_before_agent(project)
    assert before is not None
    for name in ("link/new", "link/one", "data/way/new"):
        (project / name).write_text("stray\n", encoding="utf-8")
    changed = _files_in(outside)
    if staged:
        _git(project, "add", "--all")

    assert put_back_unrequested(project, before, set()) == ([], [], [])

    assert _files_in(outside) == changed
    assert _state(project) == expected
    assert _kept(project) == ""
