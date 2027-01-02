from __future__ import annotations

import os
import shutil
import tempfile
import threading
import time
from typing import TYPE_CHECKING

import psutil
import pytest

from ralph.agents.invoke.agent_temp_dir import (
    create_private_tmpdir,
    sweep_abandoned_private_tmpdirs,
)
from ralph.pytest_shard_roots import owned_shard_root

if TYPE_CHECKING:
    from pathlib import Path

_TWO_DAYS = 2 * 86_400.0
_SHARDS = "ralph-pytest-shards"


def _age(folder: Path) -> None:
    long_ago = time.time() - _TWO_DAYS
    os.utime(folder, (long_ago, long_ago))


def _old_folder(folder: Path, *, mode: int = 0o700, content: str | None = None) -> Path:
    folder.mkdir(mode=mode, parents=True)
    folder.chmod(mode)
    if content is not None:
        (folder / "work").mkdir()
        (folder / "work" / content).write_text("mine", encoding="utf-8")
        _age(folder / "work")
    _age(folder)
    return folder


def _say_that_the_owner_has_died(folder: Path) -> None:
    started = psutil.Process().create_time() - 1000.0
    record = folder.with_name(f".{folder.name}.ralph-owner")
    record.write_text(f"{os.getpid()} {started:.3f}", encoding="utf-8")
    folder.with_name(f".{folder.name}.ralph-owner-start").unlink(missing_ok=True)


def _left_by_a_dead_run(root: Path) -> Path:
    folder = create_private_tmpdir(root)
    for thread in threading.enumerate():
        if thread.name == "ralph-private-tmpdir-sweep":
            thread.join()
    (folder / "leftover").write_text("x", encoding="utf-8")
    _say_that_the_owner_has_died(folder)
    return folder


def _start_a_shard_run() -> None:
    with owned_shard_root("verification-"):
        pass


@pytest.fixture
def shards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    return tmp_path / _SHARDS


@pytest.mark.parametrize("name", ["rails-apps", "rawresults"])
@pytest.mark.parametrize("mode", [0o755, 0o700])
def test_an_old_folder_of_a_person_keeps_its_files(tmp_path: Path, name: str, mode: int) -> None:
    folder = _old_folder(tmp_path / name, mode=mode, content="thesis.txt")

    assert sweep_abandoned_private_tmpdirs(tmp_path) == 0

    assert (folder / "work" / "thesis.txt").read_text(encoding="utf-8") == "mine"


@pytest.mark.parametrize("stamp", [b"", b"no owner", b"\xff\xfe"])
def test_a_stamp_that_names_no_owner_is_no_reason_to_delete_files(
    tmp_path: Path, stamp: bytes
) -> None:
    folder = _old_folder(tmp_path / "rawresults", content="thesis.txt")
    (tmp_path / ".rawresults.ralph-owner").write_bytes(stamp)
    abandoned = _left_by_a_dead_run(tmp_path)

    sweep_abandoned_private_tmpdirs(tmp_path)

    assert (folder / "work" / "thesis.txt").exists()
    assert not abandoned.exists()


@pytest.mark.parametrize("stamp", [b"", b"no owner", b"\xff\xfe"])
def test_a_shard_stamp_that_names_no_owner_is_no_reason_to_delete_files(
    shards: Path, stamp: bytes
) -> None:
    folder = _old_folder(shards / "notes", content="thesis.txt")
    (shards / ".notes.ralph-owner").write_bytes(stamp)

    _start_a_shard_run()

    assert (folder / "work" / "thesis.txt").exists()


def test_a_new_folder_does_not_inherit_the_stamp_of_the_one_before_it(tmp_path: Path) -> None:
    abandoned = _left_by_a_dead_run(tmp_path)
    abandoned.rename(tmp_path / "moved-away")
    abandoned.mkdir(mode=0o700)
    (abandoned / "thesis.txt").write_text("mine", encoding="utf-8")

    assert sweep_abandoned_private_tmpdirs(tmp_path) == 0

    assert (abandoned / "thesis.txt").exists()


def test_a_folder_made_by_hand_in_the_same_place_does_not_inherit_the_stamp(
    tmp_path: Path,
) -> None:
    abandoned = _left_by_a_dead_run(tmp_path)
    shutil.rmtree(abandoned)
    abandoned.mkdir(mode=0o755)
    (abandoned / "thesis.txt").write_text("mine", encoding="utf-8")

    assert sweep_abandoned_private_tmpdirs(tmp_path) == 0

    assert (abandoned / "thesis.txt").exists()


def test_a_folder_stamped_before_the_folder_record_existed_is_still_removed(
    tmp_path: Path,
) -> None:
    abandoned = _left_by_a_dead_run(tmp_path)
    (tmp_path / f".{abandoned.name}.ralph-owner-folder").unlink(missing_ok=True)

    assert sweep_abandoned_private_tmpdirs(tmp_path) == 1

    assert list(tmp_path.iterdir()) == []


def test_only_an_old_empty_private_folder_without_a_stamp_is_cleared_away(tmp_path: Path) -> None:
    _old_folder(tmp_path / "raleftover")
    _old_folder(tmp_path / "rasharedby", mode=0o755)
    (tmp_path / "rajustmade").mkdir(mode=0o700)

    assert sweep_abandoned_private_tmpdirs(tmp_path) == 1

    assert sorted(path.name for path in tmp_path.iterdir()) == ["rajustmade", "rasharedby"]


def test_folders_of_another_user_stay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    abandoned = _left_by_a_dead_run(tmp_path)
    _old_folder(tmp_path / "raleftover")
    somebody_else = os.getuid() + 1
    monkeypatch.setattr(os, "getuid", lambda: somebody_else)

    assert sweep_abandoned_private_tmpdirs(tmp_path) == 0

    assert abandoned.exists()
    assert (tmp_path / "raleftover").exists()


def test_an_old_shard_folder_without_a_stamp_keeps_its_files(shards: Path) -> None:
    folder = _old_folder(shards / "notes", content="thesis.txt")
    empty = _old_folder(shards / "verification-crashed")

    _start_a_shard_run()

    assert (folder / "work" / "thesis.txt").exists()
    assert not empty.exists()


@pytest.mark.parametrize("replaced", [False, True])
def test_a_shard_stamp_counts_only_for_the_folder_that_got_it(shards: Path, replaced: bool) -> None:
    with owned_shard_root("verification-") as root:
        records = {
            record: record.read_text(encoding="utf-8")
            for record in shards.glob(f".{root.name}.ralph-owner*")
        }
        aside = root.rename(root.with_name("aside"))
    aside.rename(root)
    for record, text in records.items():
        record.write_text(text, encoding="utf-8")
    _say_that_the_owner_has_died(root)
    if replaced:
        root.rename(shards.parent / "moved-away")
        root.mkdir(mode=0o700)
    (root / "thesis.txt").write_text("mine", encoding="utf-8")

    _start_a_shard_run()

    assert root.exists() is replaced
