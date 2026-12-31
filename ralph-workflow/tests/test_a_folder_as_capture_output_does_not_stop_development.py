from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.pipeline import runner
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.workspace import WorkspaceScope
from tests._capture_project import (
    CAPTURES,
    PNG,
    WRITES_A_FOLDER,
    WRITES_A_PICTURE,
    assert_left_and_named_anew,
    files_in,
    first_output,
    project_whose_capture_writes_a_folder,
    take_pictures,
)
from tests._capture_stand_in import capture_without_processes, copy_page

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from ralph.workspace import FsWorkspace


def _write_folder(root: Path, env: Mapping[str, str]) -> int:
    folder = root / env["RALPH_CAPTURE_OUTPUT"]
    folder.mkdir(exist_ok=True)
    (folder / "page.png").write_text("x\n")
    return 0


@pytest.fixture
def workspace(
    workspace_with_real_captures: FsWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> FsWorkspace:
    scripts = {WRITES_A_FOLDER: _write_folder, WRITES_A_PICTURE: copy_page}
    capture_without_processes(monkeypatch, tmp_path, scripts)
    return workspace_with_real_captures


@pytest.fixture
def workspace_with_real_captures(tmp_path: Path) -> FsWorkspace:
    return project_whose_capture_writes_a_folder(tmp_path)


@pytest.mark.parametrize("capture_folder_is_a_file", [False, True])
def test_the_development_agent_still_runs(
    workspace: FsWorkspace, monkeypatch: pytest.MonkeyPatch, capture_folder_is_a_file: bool
) -> None:
    if capture_folder_is_a_file:
        workspace.write(CAPTURES, "in the way")
    monkeypatch.setenv("RALPH_BROKER_SECRET", "secret")
    monkeypatch.setattr(
        runner,
        "execute_effect_with_optional_display",
        lambda *_a, **_k: runner.PipelineEvent.AGENT_SUCCESS,
    )

    event = runner.invoke_execute_effect_with_optional_display(
        InvokeAgentEffect(agent_name="dev", phase="development", prompt_file="prompt.md"),
        None,
        WorkspaceScope(workspace.root),
        display=None,
        verbosity=None,
        state=None,
        policy_bundle=None,
        pre_phase_role="execution",
        pre_phase_drain="development",
        run_id="a-run",
    )

    assert event == runner.PipelineEvent.AGENT_SUCCESS


def test_the_error_says_what_the_command_must_write(workspace: FsWorkspace) -> None:
    is_error, reply = take_pictures(workspace)

    assert is_error
    error = reply["failed_picture"]["error"]
    assert "Is a directory" in error
    assert "one PNG file to the path in RALPH_CAPTURE_OUTPUT" in error


def test_an_unusable_capture_folder_is_named_as_the_reason(workspace: FsWorkspace) -> None:
    workspace.write(CAPTURES, "in the way")

    is_error, reply = take_pictures(workspace)

    assert is_error
    assert f"the capture folder {CAPTURES} cannot be used" in reply["failed_picture"]["error"]
    assert workspace.read(CAPTURES) == "in the way"


def test_a_leftover_that_cannot_be_removed_does_not_block_later_pictures(
    workspace: FsWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = first_output(workspace)

    def refused(path: Path) -> None:
        raise PermissionError(f"not yours: {path}")

    monkeypatch.setattr("shutil.rmtree", refused)

    assert_left_and_named_anew(workspace, folder)


def test_a_folder_that_belongs_to_another_repository_is_left(workspace: FsWorkspace) -> None:
    folder = first_output(workspace)
    (folder / ".git").write_text("gitdir: /somewhere/else\n")

    assert_left_and_named_anew(workspace, folder)


def test_a_mounted_folder_inside_is_left(
    workspace: FsWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = first_output(workspace)
    (folder / "mounted").mkdir()
    monkeypatch.setattr("pathlib.Path.is_mount", lambda path: path.name == "mounted")

    assert_left_and_named_anew(workspace, folder)


def test_a_folder_left_behind_does_not_block_a_repaired_command(
    workspace_with_real_captures: FsWorkspace,
) -> None:
    workspace = workspace_with_real_captures
    assert take_pictures(workspace)[0]
    workspace.write("capture.sh", WRITES_A_PICTURE)

    is_error, reply = take_pictures(workspace)

    assert not is_error
    assert len(reply["captures"]) == 10


def test_only_the_folder_at_the_own_path_is_removed(workspace: FsWorkspace) -> None:
    folder = first_output(workspace)
    workspace.write("notes/keep.txt", "outside")
    workspace.write(f"{CAPTURES}/other/keep.txt", "beside it")
    (folder / "link").symlink_to(workspace.root / "notes")
    (folder / "file-link").symlink_to(workspace.root / "notes/keep.txt")
    workspace.write("capture.sh", WRITES_A_PICTURE)

    assert not take_pictures(workspace)[0]

    assert folder.read_bytes() == PNG
    assert workspace.read("notes/keep.txt") == "outside"
    assert workspace.read(f"{CAPTURES}/other/keep.txt") == "beside it"


def test_a_link_at_the_path_is_never_followed(workspace: FsWorkspace) -> None:
    folder = first_output(workspace)
    workspace.write("notes/keep.txt", "outside")
    (folder / "page.png").unlink()
    folder.rmdir()
    folder.symlink_to(workspace.root / "notes")
    workspace.write("capture.sh", WRITES_A_PICTURE)

    assert not take_pictures(workspace)[0]

    assert files_in(workspace.root / "notes") == {"keep.txt": b"outside"}
    assert not folder.is_symlink()


def test_a_linked_capture_folder_is_left_and_the_picture_gets_another_name(
    workspace: FsWorkspace,
) -> None:
    folder = first_output(workspace)
    captures = workspace.root / CAPTURES
    captures.rename(workspace.root / "elsewhere")
    captures.symlink_to(workspace.root / "elsewhere")

    assert_left_and_named_anew(workspace, folder)


def test_nothing_is_removed_while_git_cannot_say_what_it_tracks(workspace: FsWorkspace) -> None:
    folder = first_output(workspace)
    workspace.write(".git", "gitdir: nowhere")
    workspace.write("capture.sh", WRITES_A_PICTURE)

    assert not take_pictures(workspace)[0]

    assert (folder / "page.png").read_text() == "x\n"
