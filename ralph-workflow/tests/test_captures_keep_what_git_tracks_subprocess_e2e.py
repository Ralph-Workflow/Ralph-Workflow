from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from git import Repo

from tests._capture_project import (
    WRITES_A_PICTURE,
    assert_left_and_named_anew,
    first_output,
    project_whose_capture_writes_a_folder,
    take_pictures,
)

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.workspace import FsWorkspace

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(10)]


@pytest.fixture
def workspace(tmp_path: Path) -> FsWorkspace:
    return project_whose_capture_writes_a_folder(tmp_path)


def test_a_folder_with_tracked_files_is_left(workspace: FsWorkspace) -> None:
    folder = first_output(workspace)
    Repo.init(workspace.root).git.add("-f", str(folder))

    assert_left_and_named_anew(workspace, folder)


@pytest.mark.parametrize("bare", [False, True])
def test_a_folder_that_is_a_repository_is_left(workspace: FsWorkspace, bare: bool) -> None:
    folder = first_output(workspace)
    Repo.init(folder, bare=bare)

    assert_left_and_named_anew(workspace, folder)


def test_a_tracked_picture_is_not_overwritten(workspace: FsWorkspace) -> None:
    workspace.write("capture.sh", WRITES_A_PICTURE)
    picture = first_output(workspace)
    picture.write_bytes(b"kept by the project")
    Repo.init(workspace.root).git.add("-f", str(picture))

    assert not take_pictures(workspace)[0]

    assert picture.read_bytes() == b"kept by the project"
