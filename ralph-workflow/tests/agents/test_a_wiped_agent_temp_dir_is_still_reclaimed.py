from __future__ import annotations

import os
import shutil
import time
from typing import TYPE_CHECKING

from ralph.agents.invoke.agent_temp_dir import (
    create_private_tmpdir,
    sweep_abandoned_private_tmpdirs,
)

if TYPE_CHECKING:
    from pathlib import Path


def _created_by_a_process_that_then_died(root: Path) -> Path:
    read_end, write_end = os.pipe()
    child = os.fork()
    if child == 0:
        os.close(read_end)
        os.write(write_end, str(create_private_tmpdir(root)).encode())
        os._exit(0)
    os.close(write_end)
    created = os.read(read_end, 4096).decode()
    os.close(read_end)
    os.waitpid(child, 0)
    from pathlib import Path

    return Path(created)


def _empty_it_the_way_an_agent_tool_does(tmpdir: Path) -> None:
    for entry in tmpdir.iterdir():
        if entry.is_dir():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    (tmpdir / "unitas_audio_import_cache").mkdir()


def test_a_temp_dir_whose_contents_were_wiped_is_reclaimed_once_its_owner_dies(
    tmp_path: Path,
) -> None:
    tmpdir = _created_by_a_process_that_then_died(tmp_path)
    _empty_it_the_way_an_agent_tool_does(tmpdir)

    removed = sweep_abandoned_private_tmpdirs(tmp_path, now=time.time())

    assert removed == 1
    assert not tmpdir.exists()
    assert list(tmp_path.iterdir()) == []


def test_an_owner_record_left_by_a_temp_dir_deleted_outright_is_swept(tmp_path: Path) -> None:
    tmpdir = _created_by_a_process_that_then_died(tmp_path)
    shutil.rmtree(tmpdir)

    sweep_abandoned_private_tmpdirs(tmp_path, now=time.time())

    assert list(tmp_path.iterdir()) == []
