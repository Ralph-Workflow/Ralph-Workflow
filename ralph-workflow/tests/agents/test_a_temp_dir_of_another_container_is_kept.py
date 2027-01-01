from __future__ import annotations

import os
import threading
import time
from typing import TYPE_CHECKING

import psutil
import pytest

from ralph.agents.invoke.agent_temp_dir import (
    create_private_tmpdir,
    sweep_abandoned_private_tmpdirs,
)
from ralph.process.owner_stamp import pid_namespace

if TYPE_CHECKING:
    from pathlib import Path

_AN_HOUR = 3600.0


def _whose_owner_is_not_a_process_here(root: Path) -> Path:
    folder = create_private_tmpdir(root)
    for thread in threading.enumerate():
        if thread.name == "ralph-private-tmpdir-sweep":
            thread.join()
    (folder / "work").write_text("in use", encoding="utf-8")
    started = psutil.Process().create_time() - 1000.0
    _record(folder, "ralph-owner").write_text(f"{os.getpid()} {started:.3f}", encoding="utf-8")
    _record(folder, "ralph-owner-start").unlink(missing_ok=True)
    return folder


def _record(folder: Path, name: str) -> Path:
    return folder.with_name(f".{folder.name}.{name}")


def _came_from(folder: Path, namespace: str) -> None:
    _record(folder, "ralph-owner-namespace").write_text(namespace, encoding="utf-8")


def _another_container_on_this_machine() -> str:
    return f"{(pid_namespace() or '').split(' ')[0]} pid:[1]"


def _last_used(folder: Path, moment: float) -> None:
    for path in (*folder.iterdir(), folder):
        os.utime(path, (moment, moment))


@pytest.mark.parametrize("used_before_the_machine_started", [False, True])
def test_the_owner_in_another_container_may_still_be_running(
    tmp_path: Path, used_before_the_machine_started: bool
) -> None:
    folder = _whose_owner_is_not_a_process_here(tmp_path)
    _came_from(folder, _another_container_on_this_machine())
    if used_before_the_machine_started:
        _last_used(folder, psutil.boot_time() - _AN_HOUR)

    assert sweep_abandoned_private_tmpdirs(tmp_path) == 0

    assert (folder / "work").exists()


@pytest.mark.parametrize("namespace", ["another-boot pid:[1]", None])
def test_an_owner_from_before_the_restart_of_the_machine_is_gone(
    tmp_path: Path, namespace: str | None
) -> None:
    folder = _whose_owner_is_not_a_process_here(tmp_path)
    in_use = _whose_owner_is_not_a_process_here(tmp_path)
    for each in (folder, in_use):
        if namespace is None:
            _record(each, "ralph-owner-namespace").unlink(missing_ok=True)
        else:
            _came_from(each, namespace)
        _last_used(each, psutil.boot_time() - _AN_HOUR)
    os.utime(in_use / "work", (time.time(), time.time()))

    assert sweep_abandoned_private_tmpdirs(tmp_path) == 1

    assert not folder.exists()
    assert (in_use / "work").exists()


def test_a_dead_owner_in_our_own_container_is_still_recognized(tmp_path: Path) -> None:
    folder = _whose_owner_is_not_a_process_here(tmp_path)

    assert _record(folder, "ralph-owner-namespace").read_text(encoding="utf-8") == pid_namespace()
    assert sweep_abandoned_private_tmpdirs(tmp_path) == 1

    assert list(tmp_path.iterdir()) == []
