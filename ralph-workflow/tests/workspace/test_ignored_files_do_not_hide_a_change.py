from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.git import git_file_list
from ralph.pipeline.integration_diagnostic import observe_workspace_change
from ralph.recovery.controller import RecoveryController
from ralph.recovery.recovery_controller_options import RecoveryControllerOptions
from ralph.workspace.awareness import awareness_for_workspace, release_workspace_awareness
from ralph.workspace.fs import FsWorkspace
from ralph.workspace.probe import DefaultWorkspaceChangeProbe, take_workspace_snapshot
from tests._scenario_git import commit_file, git

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.workspace.protocol import Workspace

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(20)]

_PHASE = "development"


def _project(root: Path, *, ignored: int = 0) -> FsWorkspace:
    commit_file(root, ".gitignore", "*.png\n", "chore: ignore")
    commit_file(root, "src/main.py", "x = 1\n", "feat: source")
    for number in range(ignored):
        (root / f"{number}.png").touch()
    return FsWorkspace(root)


def _changed(probe: DefaultWorkspaceChangeProbe, workspace: FsWorkspace) -> bool | None:
    return probe.has_changed(_PHASE, workspace)


def test_ignored_files_do_not_hide_a_change_of_the_source(tmp_git_repo: Path) -> None:
    workspace = _project(tmp_git_repo, ignored=1_100)
    probe = DefaultWorkspaceChangeProbe()
    probe.observe_before(_PHASE, workspace)
    (tmp_git_repo / "src" / "main.py").write_text("x = 22\n", encoding="utf-8")

    assert _changed(probe, workspace) is True


@pytest.mark.parametrize(("limit", "answer"), [(2, None), (50, False)])
def test_more_files_than_the_limit_is_not_called_unchanged(
    tmp_git_repo: Path, limit: int, answer: bool | None
) -> None:
    workspace = _project(tmp_git_repo)
    commit_file(tmp_git_repo, "z.py", "z = 1\n", "feat: z")
    probe = DefaultWorkspaceChangeProbe(max_listed=limit)
    probe.observe_before(_PHASE, workspace)

    assert _changed(probe, workspace) is answer


def test_a_change_that_was_seen_counts_although_the_limit_is_reached(tmp_git_repo: Path) -> None:
    workspace = _project(tmp_git_repo)
    probe = DefaultWorkspaceChangeProbe(max_listed=1)
    probe.observe_before(_PHASE, workspace)
    (tmp_git_repo / ".gitignore").write_text("*.png\nlog/\n", encoding="utf-8")

    assert _changed(probe, workspace) is True


@pytest.mark.parametrize("fails_before", [True, False])
def test_a_git_that_does_not_answer_is_not_called_unchanged(
    tmp_git_repo: Path, fails_before: bool
) -> None:
    workspace = _project(tmp_git_repo)
    index = tmp_git_repo / ".git" / "index"
    good = index.read_bytes()
    probe = DefaultWorkspaceChangeProbe()
    index.write_bytes(b"damaged" if fails_before else good)
    probe.observe_before(_PHASE, workspace)
    index.write_bytes(good if fails_before else b"damaged")

    assert _changed(probe, workspace) is None


def test_a_repository_inside_the_project_is_still_watched(tmp_git_repo: Path) -> None:
    workspace = _project(tmp_git_repo)
    inner = tmp_git_repo / "inner"
    inner.mkdir()
    git(inner, "init", "-q")
    (inner / "a.txt").write_text("a\n", encoding="utf-8")
    probe = DefaultWorkspaceChangeProbe()
    probe.observe_before(_PHASE, workspace)
    (inner / "a.txt").write_text("changed\n", encoding="utf-8")

    assert _changed(probe, workspace) is True


@pytest.mark.parametrize("name", ["build/rules.mk", "target/new.c", "node_modules/mine/a.js"])
def test_a_file_git_does_not_ignore_counts_whatever_its_folder_is_called(
    tmp_git_repo: Path, name: str
) -> None:
    workspace = _project(tmp_git_repo)
    probe = DefaultWorkspaceChangeProbe()
    probe.observe_before(_PHASE, workspace)
    (tmp_git_repo / name).parent.mkdir(parents=True)
    (tmp_git_repo / name).write_text("new\n", encoding="utf-8")

    assert _changed(probe, workspace) is True


def test_a_project_in_a_folder_the_repository_around_it_ignores_is_watched(
    tmp_git_repo: Path,
) -> None:
    commit_file(tmp_git_repo, ".gitignore", "apart/\n", "chore: ignore")
    source = tmp_git_repo / "apart" / "project" / "m.py"
    source.parent.mkdir(parents=True)
    source.write_text("x = 1\n", encoding="utf-8")
    workspace = FsWorkspace(source.parent)
    probe = DefaultWorkspaceChangeProbe()
    probe.observe_before(_PHASE, workspace)
    source.write_text("x = 22\n", encoding="utf-8")

    assert _changed(probe, workspace) is True


def test_without_a_picture_from_before_the_answer_is_not_known(tmp_git_repo: Path) -> None:
    assert _changed(DefaultWorkspaceChangeProbe(), _project(tmp_git_repo)) is None


@pytest.mark.parametrize("reported", [False, True])
@pytest.mark.parametrize(("before", "after"), [(0o644, 0o755), (0o755, 0o644)])
def test_a_changed_executable_bit_is_a_change(
    tmp_git_repo: Path, before: int, after: int, reported: bool
) -> None:
    workspace = _project(tmp_git_repo)
    source = tmp_git_repo / "src" / "main.py"
    source.chmod(before)
    awareness = awareness_for_workspace(tmp_git_repo)
    try:
        probe = DefaultWorkspaceChangeProbe()
        probe.observe_before(_PHASE, workspace)
        source.chmod(after)
        if reported:
            awareness.record(str(source))

        assert _changed(probe, workspace) is True
    finally:
        release_workspace_awareness(tmp_git_repo)


def test_a_reported_file_that_is_as_before_is_no_change(tmp_git_repo: Path) -> None:
    workspace = _project(tmp_git_repo)
    source = tmp_git_repo / "src" / "main.py"
    source.chmod(0o755)
    awareness = awareness_for_workspace(tmp_git_repo)
    try:
        probe = DefaultWorkspaceChangeProbe()
        probe.observe_before(_PHASE, workspace)
        awareness.record(str(source))

        assert _changed(probe, workspace) is False
    finally:
        release_workspace_awareness(tmp_git_repo)


class _NoPictureBefore(DefaultWorkspaceChangeProbe):
    def observe_before(self, phase: str, workspace: Workspace) -> None:
        raise OSError(f"no picture of {workspace} for {phase}")


@pytest.mark.parametrize("probe", [None, _NoPictureBefore()])
def test_integration_work_without_a_picture_from_before_is_not_called_unchanged(
    tmp_git_repo: Path, probe: DefaultWorkspaceChangeProbe | None
) -> None:
    controller = RecoveryController(options=RecoveryControllerOptions(workspace_probe=probe))
    new = tmp_git_repo / "new.py"

    answer = observe_workspace_change(controller, tmp_git_repo, new.touch)

    assert new.exists()
    assert answer is None


def test_outside_git_nothing_is_asked_of_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(git_file_list, "run_git", None)
    (tmp_path / "a.txt").write_text("a\n", encoding="utf-8")

    assert set(take_workspace_snapshot(FsWorkspace(tmp_path))) == {"a.txt"}
