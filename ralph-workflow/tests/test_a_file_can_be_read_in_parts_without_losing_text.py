from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.workspace import FsWorkspace, MemoryWorkspace

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.workspace import Workspace

_TEXT = "plan → 90 min, é and 🎮 “quoted” done\n" * 3


@pytest.fixture(params=["disk", "memory"])
def workspace(request: pytest.FixtureRequest, tmp_path: Path) -> Workspace:
    made: Workspace = FsWorkspace(tmp_path) if request.param == "disk" else MemoryWorkspace()
    made.write("note.md", _TEXT)
    return made


@pytest.mark.parametrize("size", [1, 2, 3, 4, 5, 7, 16, 1000])
def test_parts_at_fixed_offsets_join_to_the_whole_text(workspace: Workspace, size: int) -> None:
    total = len(_TEXT.encode())

    parts = [
        workspace.read_bytes("note.md", offset=offset, limit=size)[0]
        for offset in range(0, total, size)
    ]

    assert "".join(parts) == _TEXT


@pytest.mark.parametrize("size", [1, 2, 3, 4, 5, 7, 16, 1000])
def test_following_the_returned_size_joins_to_the_whole_text(
    workspace: Workspace, size: int
) -> None:
    offset = 0
    text = ""
    more = True
    while more:
        part, about = workspace.read_bytes("note.md", offset=offset, limit=size)
        returned = about["returned_bytes"]
        assert isinstance(returned, int)
        assert returned > 0
        text += part
        offset += returned
        more = about["truncated"] is True

    assert text == _TEXT


def test_an_empty_part_stays_empty(workspace: Workspace) -> None:
    text, about = workspace.read_bytes("note.md", offset=5, limit=0)

    assert text == ""
    assert about["returned_bytes"] == 0


def test_a_file_that_is_not_text_is_still_refused(tmp_path: Path) -> None:
    (tmp_path / "sound.bin").write_bytes(b"ab\xff\xfe\x00cd")

    with pytest.raises(UnicodeDecodeError):
        FsWorkspace(tmp_path).read_bytes("sound.bin", offset=0, limit=5)
