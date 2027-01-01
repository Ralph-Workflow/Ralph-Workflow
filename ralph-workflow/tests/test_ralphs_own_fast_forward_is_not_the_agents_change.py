from __future__ import annotations

import os
import shutil
from typing import TYPE_CHECKING

import pytest
from git import Repo

from ralph.pipeline.auto_integrate_catchup import (
    CATCHUP_DEFERRED_LOCAL_EDITS,
    CATCHUP_FAST_FORWARDED,
    AgentPhaseActivity,
    attempt_catchup_fast_forward,
)
from ralph.pipeline.auto_integrate_ff import fast_forward_target
from ralph.workspace.fs import FsWorkspace
from ralph.workspace.probe import DefaultWorkspaceChangeProbe
from tests._file_clock import let_the_file_clock_move_on
from tests.test_catchup_fast_forwards_during_agent_phases import (
    _commit,
    _config,
    _feature_behind_main,
    _head,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(15)]

_PHASE = "development"


def _write(name: str, text: str) -> Callable[[Path], None]:
    def edit(root: Path) -> None:
        (root / name).write_text(text, encoding="utf-8")

    return edit


def _delete(name: str) -> Callable[[Path], None]:
    return lambda root: (root / name).unlink()


def _nothing(_root: Path) -> None:
    return None


def _main_lands_more(feature: Path) -> str:
    root = feature.parent / "project"
    (root / "added.txt").write_text("from main\n", encoding="utf-8")
    (root / "notes.txt").unlink()
    return _commit(Repo(root), "main adds one file and deletes another")


def _catch_up(feature: Path) -> str:
    return attempt_catchup_fast_forward(_config(), feature, agent_phases=AgentPhaseActivity())


class _WorkspaceThatTracksAFile(FsWorkspace):
    def peek_dirty_paths(self) -> list[str]:
        return ["app.txt"]


def _observed(root: Path, max_files: int = 1000) -> tuple[DefaultWorkspaceChangeProbe, FsWorkspace]:
    probe = DefaultWorkspaceChangeProbe(max_files=max_files)
    workspace = FsWorkspace(root)
    probe.observe_before(_PHASE, workspace)
    return probe, workspace


@pytest.mark.parametrize(
    ("before", "after", "changed"),
    [
        (_nothing, _nothing, False),
        (_nothing, _write("app.txt", "v2, edited\n"), True),
        (_nothing, _write("added.txt", "edited\n"), True),
        (_nothing, _delete("app.txt"), True),
        (_nothing, _delete("added.txt"), True),
        (_nothing, _write("notes.txt", "written again\n"), True),
        (_nothing, _write("new.txt", "the agent's\n"), True),
        (_write("new.txt", "the agent's\n"), _nothing, True),
        (_write("app.txt", "v2\n"), _nothing, True),
        (_write("added.txt", "from main\n"), _nothing, True),
    ],
)
def test_only_the_agents_own_edits_count_as_its_change(
    tmp_path: Path,
    before: Callable[[Path], None],
    after: Callable[[Path], None],
    changed: bool,
) -> None:
    feature, _repo, _newest = _feature_behind_main(tmp_path)
    _main_lands_more(feature)
    probe, workspace = _observed(feature)

    before(feature)
    assert _catch_up(feature) == CATCHUP_FAST_FORWARDED
    after(feature)

    assert probe.has_changed(_PHASE, workspace) is changed


def _executable(root: Path) -> None:
    (root / "app.txt").chmod(0o755)


def _plain(root: Path) -> None:
    (root / "app.txt").chmod(0o644)


@pytest.mark.parametrize(("after", "changed"), [(_nothing, False), (_plain, True)])
def test_an_executable_bit_that_the_fast_forward_brings_is_not_the_agents(
    tmp_path: Path, after: Callable[[Path], None], changed: bool
) -> None:
    feature, _repo, _newest = _feature_behind_main(tmp_path)
    root = feature.parent / "project"
    _executable(root)
    _commit(Repo(root), "main makes the file executable")
    probe, workspace = _observed(feature)

    assert _catch_up(feature) == CATCHUP_FAST_FORWARDED
    after(feature)

    assert probe.has_changed(_PHASE, workspace) is changed


def test_a_revert_before_the_fast_forward_counts(tmp_path: Path) -> None:
    feature, _repo, _newest = _feature_behind_main(tmp_path)
    (feature / "app.txt").write_text("left by an earlier attempt\n", encoding="utf-8")
    probe, workspace = _observed(feature)

    (feature / "app.txt").write_text("v1\n", encoding="utf-8")
    assert _catch_up(feature) == CATCHUP_FAST_FORWARDED

    assert probe.has_changed(_PHASE, workspace) is True


@pytest.mark.parametrize(
    ("before", "after", "changed"),
    [
        (_nothing, _nothing, False),
        (_write("app.txt", "v1\n"), _nothing, True),
        (_nothing, _write("app.txt", "v2, edited\n"), True),
    ],
)
def test_a_file_that_the_workspace_tracks_is_compared_with_its_moved_state(
    tmp_path: Path,
    before: Callable[[Path], None],
    after: Callable[[Path], None],
    changed: bool,
) -> None:
    feature, _repo, _newest = _feature_behind_main(tmp_path)
    workspace = _WorkspaceThatTracksAFile(feature)
    probe = DefaultWorkspaceChangeProbe()
    probe.observe_before(_PHASE, workspace)

    before(feature)
    assert _catch_up(feature) == CATCHUP_FAST_FORWARDED
    after(feature)

    assert probe.has_changed(_PHASE, workspace) is changed


def test_several_fast_forwards_in_one_attempt_are_all_ralphs(tmp_path: Path) -> None:
    feature, _repo, _newest = _feature_behind_main(tmp_path)
    probe, workspace = _observed(feature)

    assert _catch_up(feature) == CATCHUP_FAST_FORWARDED
    _main_lands_more(feature)
    assert _catch_up(feature) == CATCHUP_FAST_FORWARDED

    assert probe.has_changed(_PHASE, workspace) is False


def test_a_refused_fast_forward_hides_no_edit(tmp_path: Path) -> None:
    feature, _repo, _newest = _feature_behind_main(tmp_path)
    probe, workspace = _observed(feature)

    (feature / "app.txt").write_text("agent edit in progress\n", encoding="utf-8")
    assert _catch_up(feature) == CATCHUP_DEFERRED_LOCAL_EDITS

    assert probe.has_changed(_PHASE, workspace) is True


@pytest.mark.parametrize("works", [False, True])
def test_files_that_only_come_into_view_are_not_a_change(tmp_path: Path, works: bool) -> None:
    feature, _repo, _newest = _feature_behind_main(tmp_path)
    for name in ("one", "two", "three"):
        path = feature / f"{name}.log"
        path.write_text("old\n", encoding="utf-8")
        os.utime(path, (1, 1))
    main_root = feature.parent / "project"
    for number in range(6):
        (main_root / f"a{number}.txt").write_text("from main\n", encoding="utf-8")
    _commit(Repo(main_root), "main adds files")
    probe, workspace = _observed(feature, max_files=3)

    assert _catch_up(feature) == CATCHUP_FAST_FORWARDED
    if works:
        for name in ("one", "two", "three"):
            (feature / f"{name}.log").write_text("the agent's\n", encoding="utf-8")

    assert probe.has_changed(_PHASE, workspace) is works


def _old_file(path: Path) -> Path:
    path.write_text("made long ago\n", encoding="utf-8")
    os.utime(path, (1, 1))
    return path


def _copy_in(source: Path, target: Path) -> None:
    shutil.copy2(source, target)


def _move_in(source: Path, target: Path) -> None:
    source.rename(target)


@pytest.mark.parametrize("bring", [_copy_in, _move_in])
def test_a_new_file_with_an_old_date_is_the_agents_change(
    tmp_path: Path, bring: Callable[[Path, Path], None]
) -> None:
    feature, _repo, _newest = _feature_behind_main(tmp_path)
    source = _old_file(tmp_path / "elsewhere.txt")
    probe, workspace = _observed(feature)

    assert _catch_up(feature) == CATCHUP_FAST_FORWARDED
    bring(source, feature / "brought.txt")

    assert probe.has_changed(_PHASE, workspace) is True


@pytest.mark.parametrize("works", [False, True])
def test_a_checkout_that_was_just_copied_has_no_change_of_its_own(
    tmp_path: Path, works: bool
) -> None:
    feature, _repo, _newest = _feature_behind_main(tmp_path)
    names = ("one", "two", "three")
    for name in names:
        _old_file(feature / f"{name}.log")
    main_root = feature.parent / "project"
    for number in range(6):
        (main_root / f"a{number}.txt").write_text("from main\n", encoding="utf-8")
    _commit(Repo(main_root), "main adds files")
    copy = tmp_path / "copy"
    shutil.copytree(feature, copy, symlinks=True)
    shutil.rmtree(feature)
    copy.rename(feature)
    let_the_file_clock_move_on(feature, tmp_path / "marker")
    probe, workspace = _observed(feature, max_files=3)

    assert _catch_up(feature) == CATCHUP_FAST_FORWARDED
    if works:
        for name in names:
            (feature / f"{name}.log").write_text("the agent's\n", encoding="utf-8")

    assert probe.has_changed(_PHASE, workspace) is works


def test_an_ignored_old_file_that_main_stops_ignoring_is_not_a_change(tmp_path: Path) -> None:
    feature, _repo, _newest = _feature_behind_main(tmp_path)
    main_root = feature.parent / "project"
    (main_root / ".gitignore").write_text("*.log\n", encoding="utf-8")
    _commit(Repo(main_root), "main ignores logs")
    assert _catch_up(feature) == CATCHUP_FAST_FORWARDED
    _old_file(feature / "build.log")
    let_the_file_clock_move_on(feature, tmp_path / "marker")
    probe, workspace = _observed(feature)
    (main_root / ".gitignore").write_text("*.tmp\n", encoding="utf-8")
    _commit(Repo(main_root), "main ignores logs no longer")

    assert _catch_up(feature) == CATCHUP_FAST_FORWARDED

    assert probe.has_changed(_PHASE, workspace) is False


def test_a_run_on_the_target_branch_is_covered_too(tmp_path: Path) -> None:
    feature, feature_repo, newest = _feature_behind_main(tmp_path)
    probe, workspace = _observed(feature)

    fast_forward_target(feature.parent / "project", "feature", newest)

    assert _head(feature_repo) == newest
    assert probe.has_changed(_PHASE, workspace) is False
