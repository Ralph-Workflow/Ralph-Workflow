from __future__ import annotations

import fcntl
import gc
import os
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from ralph.cli.commands.run import run_start_retention_sweep
from ralph.mcp.explore.recovery import HealthState, RecoveryScheduler
from ralph.mcp.protocol.env import MCP_SNAPSHOT_DIR_ENV
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.server import TransportRepetitionTracker, lifecycle
from ralph.mcp.server.runtime_session import FileBackedSession
from ralph.mcp.server.snapshot_retention import (
    IN_USE_FILENAME,
    SWEEP_SECONDS,
    hold_snapshot,
    sweep_snapshot_folders,
)
from ralph.mcp.upstream.models import UpstreamTool
from ralph.mcp.upstream.tool_catalog_cache import (
    publish_tool_catalog_to_parent,
    read_snapshot_from_disk,
)

_DAY = 86400.0
_NOW = 100 * _DAY


def _folder(root: Path, name: str, *, age_days: float, file_age_days: float | None = None) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    saved = folder / "session.json"
    saved.write_text("{}", encoding="utf-8")
    _age(saved, age_days if file_age_days is None else file_age_days)
    _age(folder, age_days)
    return folder


def _age(path: Path, days: float) -> None:
    moment = _NOW - days * _DAY
    os.utime(path, (moment, moment))


def _sweep(root: Path) -> int:
    return sweep_snapshot_folders(root, max_age_seconds=7 * _DAY, now=lambda: _NOW)


def _tracker(project: Path) -> TransportRepetitionTracker:
    folder = lifecycle.snapshot_dir(project, "commit-plumbing")
    return TransportRepetitionTracker.from_parent_owned_state({MCP_SNAPSHOT_DIR_ENV: str(folder)})


def test_the_repeated_errors_of_one_project_do_not_count_for_another(tmp_path: Path) -> None:
    first, second = _tracker(tmp_path / "first"), _tracker(tmp_path / "second")

    assert [first.observe("same error") for _ in range(3)] == [False, False, True]
    assert second.observe("same error") is False


def test_a_project_finds_its_own_snapshot_again(tmp_path: Path) -> None:
    (tmp_path / "project").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "project")

    folder = lifecycle.snapshot_dir(tmp_path / "project", "unit-a")

    assert lifecycle.snapshot_dir(tmp_path / "link", "unit-a") == folder
    assert lifecycle.snapshot_dir(tmp_path / "project", "unit-b") != folder


def _interrupt_once(monkeypatch: pytest.MonkeyPatch, other_writer: object) -> None:
    really_replace = Path.replace
    waiting = [other_writer]

    def replace(self: Path, target: Path) -> Path:
        if waiting:
            write = waiting.pop()
            assert callable(write)
            write()
        return really_replace(self, target)

    monkeypatch.setattr(Path, "replace", replace)


def test_two_writers_of_the_tool_catalog_leave_a_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def publish(name: str) -> None:
        tool = UpstreamTool(name=name, description="", input_schema={})
        publish_tool_catalog_to_parent(tmp_path, {"server": [tool]})

    _interrupt_once(monkeypatch, lambda: publish("second"))

    publish("first")

    saved = read_snapshot_from_disk(tmp_path)
    assert saved.present
    assert [tool.name for tool in saved.value["server"]] == ["first"]
    assert [path.name for path in (tmp_path / ".agent" / "mcp").iterdir()] == [
        "parent_catalog.json"
    ]


def test_two_writers_of_the_index_state_keep_the_last_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = (RecoveryScheduler(workspace_root=tmp_path) for _ in range(2))
    _interrupt_once(monkeypatch, second.mark_building)

    first.mark_read_only()

    assert RecoveryScheduler(workspace_root=tmp_path).health is HealthState.DEGRADED
    assert [path.name for path in (tmp_path / ".agent" / "ralph-explore").iterdir()] == [
        "recovery_state.json"
    ]


def test_only_old_unused_folders_are_removed(tmp_path: Path) -> None:
    root = tmp_path / "snapshots"
    outside = _folder(tmp_path, "outside", age_days=30)
    old = _folder(root, "old", age_days=30)
    kept = [
        _folder(root, "young", age_days=6),
        _folder(root, "just-started", age_days=1, file_age_days=30),
        _folder(root, "written-to", age_days=30, file_age_days=1),
        _folder(root, "in-use", age_days=30),
        _folder(root, "with-folder", age_days=30),
        _folder(root, "with-link", age_days=30),
    ]
    in_use, with_folder, with_link = kept[3:]
    (with_folder / "inner").mkdir()
    _age(with_folder / "inner", 30)
    (with_link / "link").symlink_to(outside)
    (root / "link").symlink_to(outside)
    moment = _NOW - 30 * _DAY
    os.utime(root / "link", (moment, moment), follow_symlinks=False)
    (root / "file").write_text("x", encoding="utf-8")
    _age(root / "file", 30)
    with hold_snapshot(in_use):
        for folder in kept[3:]:
            for path in folder.iterdir():
                if not path.is_symlink():
                    _age(path, 30)
            _age(folder, 30)

        assert _sweep(root) == 1

    assert not old.exists()
    assert all(folder.is_dir() for folder in kept)
    assert (root / "link").is_symlink()
    assert (root / "file").exists()
    assert [path.name for path in outside.iterdir()] == ["session.json"]


def test_a_folder_is_removed_once_nobody_uses_it(tmp_path: Path) -> None:
    folder = _folder(tmp_path, "left", age_days=30)
    hold_snapshot(folder).close()
    _age(folder / IN_USE_FILENAME, 30)
    _age(folder, 30)

    assert _sweep(tmp_path) == 1
    assert not folder.exists()


def test_a_snapshot_folder_that_is_a_link_is_left_alone(tmp_path: Path) -> None:
    _folder(tmp_path / "elsewhere", "old", age_days=30)
    (tmp_path / "snapshots").symlink_to(tmp_path / "elsewhere")

    assert _sweep(tmp_path / "snapshots") == 0
    assert _sweep(tmp_path / "missing") == 0
    assert (tmp_path / "elsewhere" / "old").is_dir()


def test_a_sweep_stops_when_its_time_is_over(tmp_path: Path) -> None:
    for number in range(5):
        _folder(tmp_path, f"old-{number}", age_days=30)
    ticks = iter([0.0, 0.0, 0.0, SWEEP_SECONDS])

    removed = sweep_snapshot_folders(
        tmp_path, max_age_seconds=7 * _DAY, now=lambda: _NOW, monotonic=lambda: next(ticks)
    )

    assert removed == 2
    assert len(list(tmp_path.iterdir())) == 3


def test_a_folder_that_cannot_be_removed_does_not_stop_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a", "b", "c"):
        _folder(tmp_path, name, age_days=30)
    refused: list[str] = []

    def rmtree(path: str) -> None:
        refused.append(Path(path).name)
        raise PermissionError("refused")

    monkeypatch.setattr("shutil.rmtree", rmtree)

    assert _sweep(tmp_path) == 0
    assert sorted(refused) == ["a", "b", "c"]


def test_a_folder_removed_while_a_start_waits_for_it_is_made_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _folder(tmp_path, "same", age_days=30)
    really_lock = fcntl.flock
    sweeps = [lambda: _sweep(tmp_path)]

    def flock(descriptor: int, operation: int) -> None:
        if sweeps:
            _age(folder / IN_USE_FILENAME, 30)
            _age(folder, 30)
            assert sweeps.pop()() == 1
        really_lock(descriptor, operation)

    monkeypatch.setattr("fcntl.flock", flock)

    with hold_snapshot(folder):
        assert (folder / IN_USE_FILENAME).exists()
        _age(folder / IN_USE_FILENAME, 30)
        _age(folder, 30)
        assert _sweep(tmp_path) == 0


def test_a_start_clears_old_folders_and_goes_on_when_that_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    root = tmp_path / "home" / ".cache" / "ralph-workflow" / "dev" / "mcp-snapshots"
    old = _folder(root, "old", age_days=30)
    warnings: list[str] = []

    def start() -> None:
        run_start_retention_sweep(
            tmp_path, keep_run_id=None, retention_max_age_seconds=None, emit_warning=warnings.append
        )

    start()
    assert not old.exists()

    root.chmod(0o000)
    try:
        start()
    finally:
        root.chmod(0o700)
    assert warnings == []


@pytest.mark.parametrize(
    ("own_days", "other_age_days", "stays"),
    [(0.01, 6, True), (0.01, 8, False), (30, 8, True), (30, 31, False)],
)
def test_a_start_removes_folders_of_other_projects_only_after_both_ages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    own_days: float,
    other_age_days: float,
    stays: bool,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    project = tmp_path / "own"
    project.mkdir()
    own = lifecycle.snapshot_dir(project, "unit-a")
    other = lifecycle.snapshot_dir(tmp_path / "other", "unit-a")
    moment = own.stat().st_mtime - other_age_days * _DAY
    os.utime(other, (moment, moment))

    run_start_retention_sweep(
        project,
        keep_run_id=None,
        retention_max_age_seconds=own_days * _DAY,
        emit_warning=pytest.fail,
    )

    assert other.exists() is stays
    assert own.exists()


@pytest.mark.parametrize("mode", [0o644, 0o666])
def test_an_unchanged_tool_catalog_is_private_again_after_it_is_saved(
    tmp_path: Path, mode: int
) -> None:
    catalog = {"server": [UpstreamTool(name="tool", description="", input_schema={})]}
    publish_tool_catalog_to_parent(tmp_path, catalog)
    saved = tmp_path / ".agent" / "mcp" / "parent_catalog.json"
    saved.chmod(mode)

    publish_tool_catalog_to_parent(tmp_path, catalog)

    assert saved.stat().st_mode & 0o777 == 0o600
    assert read_snapshot_from_disk(tmp_path).value.keys() == {"server"}


def test_a_running_server_whose_folder_was_removed_goes_on(tmp_path: Path) -> None:
    folder = lifecycle.snapshot_dir(tmp_path, "unit-a")
    tracker = _tracker(tmp_path)
    used = lifecycle.snapshot_dir(tmp_path, "commit-plumbing")
    saved = tmp_path / "session.json"
    saved.write_text('{"session_id": "s", "run_id": "unit-a"}', encoding="utf-8")
    session = FileBackedSession(saved, workspace_root=tmp_path)
    assert tracker.observe("same error") is False
    for each in (folder, used):
        for path in (*each.iterdir(), each):
            _age(path, 30)

    assert _sweep(folder.parent) == 2

    assert session.session_id == "s"
    assert [tracker.observe("same error") for _ in range(2)] == [False, True]
    assert used.is_dir()
    assert lifecycle.snapshot_dir(tmp_path, "unit-a") == folder
    assert folder.is_dir()


def test_a_running_tool_server_holds_its_snapshot_until_it_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = AgentSession(session_id="s", run_id="unit-a", drain="planning", capabilities=set())
    monkeypatch.setattr(lifecycle, "served_tool_entries", lambda *_a, **_k: [{"name": "read_file"}])
    process = MagicMock(pid=2_147_412_345)
    process.poll.return_value = None
    process.wait.return_value = 0
    listening_socket = MagicMock()
    listening_socket.fileno.return_value = 7
    deps = lifecycle.LifecycleDeps(
        reserve_listening_socket=lambda: ("127.0.0.1", 53123, listening_socket),
        create_session_file=lambda _root, _session: tmp_path / "session.json",
        subprocess_env=lambda _session_file: {},
        spawn_process=lambda *_a, **_k: process,
        preflight=lambda *_a: None,
        preflight_timeout=lambda: timedelta(seconds=1),
    )
    folder = lifecycle.snapshot_dir(tmp_path, "unit-a")

    def sweep() -> int:
        gc.collect()
        for path in (*folder.iterdir(), folder):
            _age(path, 30)
        return _sweep(folder.parent)

    bridge = lifecycle.start_mcp_server(session, lifecycle.FsWorkspace(tmp_path), deps=deps)

    assert sweep() == 0
    bridge.shutdown()
    assert sweep() == 1
