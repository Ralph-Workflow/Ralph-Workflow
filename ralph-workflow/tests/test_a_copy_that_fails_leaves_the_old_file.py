from __future__ import annotations

import errno
import os
import resource
import shutil
import signal
from contextlib import contextmanager
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from ralph.mcp.artifacts.file_backend import PathFileBackend
from ralph.workspace import FsWorkspace

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_OLD = "x = 1\n" * 800
_LONG = "y = 2\n" * 4000


@contextmanager
def _files_end_at(size: int) -> Iterator[None]:
    limits = resource.getrlimit(resource.RLIMIT_FSIZE)
    handler = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (size, limits[1]))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limits)
        signal.signal(signal.SIGXFSZ, handler)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "long.py").write_text(_LONG)
    (tmp_path / "app.py").write_text(_OLD)
    return tmp_path


@pytest.mark.parametrize("has_second_name", [False, True])
def test_a_copy_that_does_not_fit_leaves_the_old_file(root: Path, *, has_second_name: bool) -> None:
    if has_second_name:
        os.link(root / "app.py", root / "second.py")

    with (
        _files_end_at(8000),
        pytest.raises(OSError, match=r"File too large\. The file is unchanged"),
    ):
        FsWorkspace(root).copy("long.py", "app.py", overwrite=True)

    assert (root / "app.py").read_text() == _OLD
    assert not list(root.glob(".ralph-write*"))


def test_a_copy_to_a_new_name_that_does_not_fit_leaves_nothing_behind(root: Path) -> None:
    with (
        _files_end_at(8000),
        pytest.raises(OSError, match=r"File too large\. The file was not created"),
    ):
        FsWorkspace(root).copy("long.py", "new.py")

    assert sorted(file.name for file in root.iterdir()) == ["app.py", "long.py"]


def test_a_directory_copy_that_fails_leaves_the_old_files_whole(root: Path) -> None:
    (root / "from").mkdir()
    (root / "to").mkdir()
    shutil.copy(root / "long.py", root / "from" / "app.py")
    shutil.copy(root / "app.py", root / "to" / "app.py")

    with _files_end_at(8000), pytest.raises(OSError, match="The file is unchanged"):
        FsWorkspace(root).copy("from", "to", overwrite=True)

    assert (root / "to" / "app.py").read_text() == _OLD


def test_no_room_for_a_copy_in_place_is_noticed_before_the_file_is_opened(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    os.link(root / "app.py", root / "second.py")
    monkeypatch.setattr(shutil, "disk_usage", lambda _folder: SimpleNamespace(free=2))

    with pytest.raises(OSError, match=r"2 bytes are free .* The file is unchanged") as caught:
        FsWorkspace(root).copy("long.py", "app.py", overwrite=True)

    assert caught.value.errno == errno.ENOSPC
    assert (root / "app.py").read_text() == _OLD


def test_a_kill_before_the_swap_leaves_the_old_file(root: Path) -> None:
    class Killed(BaseException):
        pass

    class KilledAtTheSwap(PathFileBackend):
        def replace(self, source: Path, destination: Path) -> None:
            raise Killed

    with pytest.raises(Killed):
        FsWorkspace(root, backend=KilledAtTheSwap()).copy("long.py", "app.py", overwrite=True)

    assert (root / "app.py").read_text() == _OLD


def test_a_copy_takes_the_mode_along_and_keeps_links(root: Path) -> None:
    (root / "long.py").chmod(0o750)
    (root / "link.py").symlink_to("app.py")
    os.link(root / "app.py", root / "second.py")
    (root / "folder").mkdir()
    workspace = FsWorkspace(root)

    workspace.copy("long.py", "link.py", overwrite=True)
    workspace.copy("long.py", "folder", overwrite=True)

    assert (root / "link.py").is_symlink()
    assert (root / "second.py").read_text() == _LONG
    assert (root / "app.py").stat().st_mode & 0o777 == 0o750
    assert (root / "folder" / "long.py").read_text() == _LONG


def test_a_file_copied_onto_itself_is_refused(root: Path) -> None:
    with pytest.raises(shutil.SameFileError):
        FsWorkspace(root).copy("app.py", "app.py", overwrite=True)

    assert (root / "app.py").read_text() == _OLD
