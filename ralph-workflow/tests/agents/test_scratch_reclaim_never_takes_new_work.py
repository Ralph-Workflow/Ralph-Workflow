from __future__ import annotations

import os
import shutil
import sys
import tarfile
import time
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from ralph.agents.invoke.agent_scratch import reclaimable_location
from ralph.agents.invoke.agent_scratch_reclaim import (
    reclaim_unused_scratch,
    record_scratch_claims,
    scratch_claims,
)
from ralph.workspace.fs import FsWorkspace

_THREE_HOURS = 3 * 3600.0


@pytest.fixture(autouse=True)
def _no_other_processes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(psutil, "process_iter", lambda: [])


def _folder(workspace: Path, name: str, *files: str) -> Path:
    folder = workspace / ".agent" / "scratch" / name
    folder.mkdir(parents=True)
    for file in files or ("data.bin",):
        (folder / file).write_text("x", encoding="utf-8")
    return folder


def _reclaim_later(workspace: Path) -> int:
    return reclaim_unused_scratch(workspace, roots=(), now=time.time() + _THREE_HOURS)


def _write_as_if_later(path: Path) -> None:
    later = time.time() + _THREE_HOURS
    path.write_text("new work", encoding="utf-8")
    os.utime(path, (later, later))


def test_new_scratch_that_kept_its_old_dates_is_not_reclaimed(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "data.bin").write_text("x", encoding="utf-8")
    for path in (source / "data.bin", source):
        os.utime(path, (1.0, 1.0))
    scratch = tmp_path / ".agent" / "scratch"
    scratch.mkdir(parents=True)
    shutil.copytree(source, scratch / "copied")
    with tarfile.open(scratch / "archive.tar", "w") as archive:
        archive.add(source, arcname="unpacked")
    with tarfile.open(scratch / "archive.tar") as archive:
        archive.extractall(scratch, filter="data")
    shutil.copy2(source / "data.bin", scratch / "download.bin")
    assert (scratch / "copied").stat().st_mtime == 1.0
    assert (scratch / "unpacked" / "data.bin").stat().st_mtime == 1.0

    assert reclaim_unused_scratch(tmp_path, roots=()) == 0

    assert {path.name for path in scratch.iterdir()} == {
        "copied",
        "archive.tar",
        "unpacked",
        "download.bin",
    }


def test_a_file_written_after_the_age_check_keeps_the_whole_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _folder(tmp_path, "revived", "a", "b", "c")
    listed = psutil.disk_partitions

    def _write_between_check_and_deletion(*, all: bool) -> object:
        _write_as_if_later(folder / "new.txt")
        return listed(all=all)

    monkeypatch.setattr(psutil, "disk_partitions", _write_between_check_and_deletion)

    assert _reclaim_later(tmp_path) == 0
    assert {path.name for path in folder.iterdir()} == {"a", "b", "c", "new.txt"}


def test_a_file_changed_while_its_folder_is_being_deleted_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _folder(tmp_path, "busy", "a", "b", "c")
    delete = FsWorkspace.delete
    rewritten: list[Path] = []

    def _rewrite_another_file(self: FsWorkspace, path: str, *, recursive: bool = False) -> None:
        delete(self, path, recursive=recursive)
        if not rewritten:
            rewritten.append(next(folder.iterdir()))
            _write_as_if_later(rewritten[0])

    monkeypatch.setattr(FsWorkspace, "delete", _rewrite_another_file)

    assert _reclaim_later(tmp_path) == 0
    assert rewritten[0].read_text(encoding="utf-8") == "new work"


def test_scratch_with_a_mount_inside_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mounted = _folder(tmp_path, "mounted")
    plain = _folder(tmp_path, "plain")

    def _mounts(*, all: bool) -> list[SimpleNamespace]:
        return [SimpleNamespace(mountpoint=str(mounted.resolve() / "source"))] if all else []

    monkeypatch.setattr(psutil, "disk_partitions", _mounts)

    assert _reclaim_later(tmp_path) == 1
    assert (mounted / "data.bin").exists()
    assert not plain.exists()


def test_nothing_is_deleted_when_the_mounts_cannot_be_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _folder(tmp_path, "unknown")

    def _refuse(*, all: bool) -> list[SimpleNamespace]:
        raise PermissionError("no mount table")

    monkeypatch.setattr(psutil, "disk_partitions", _refuse)

    assert _reclaim_later(tmp_path) == 0
    assert (folder / "data.bin").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX permissions")
def test_scratch_that_cannot_be_read_is_kept_whole(tmp_path: Path) -> None:
    if os.geteuid() == 0:
        pytest.skip("root reads every folder")
    folder = _folder(tmp_path, "locked")
    hidden = folder / "hidden"
    hidden.mkdir(mode=0o000)
    try:
        assert _reclaim_later(tmp_path) == 0
    finally:
        hidden.chmod(0o700)
    assert (folder / "data.bin").exists()


def test_idle_scratch_with_links_is_removed_without_touching_their_targets(tmp_path: Path) -> None:
    outside = tmp_path / "project"
    outside.mkdir()
    (outside / "kept.txt").write_text("x", encoding="utf-8")
    folder = _folder(tmp_path, "build")
    (folder / "deps").mkdir()
    os.link(folder / "data.bin", folder / "deps" / "same.bin")
    (folder / "deps" / "project").symlink_to(outside, target_is_directory=True)

    assert _reclaim_later(tmp_path) == 1

    assert not folder.exists()
    assert (outside / "kept.txt").exists()


def test_a_projects_own_tmp_folder_is_never_reclaimed(tmp_path: Path) -> None:
    target = tmp_path / "tmp" / "build"
    target.mkdir(parents=True)
    record_scratch_claims(tmp_path, (target,))

    assert not reclaimable_location(target, tmp_path, ())
    assert _reclaim_later(tmp_path) == 0
    assert target.is_dir()
    assert scratch_claims(tmp_path) == ()
