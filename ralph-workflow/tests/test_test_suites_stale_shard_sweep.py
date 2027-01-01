from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

import psutil
import pytest

from ralph import test_suites as test_suites_module
from ralph.process.owner_stamp import pid_namespace
from tests._test_test_suites_helpers import _FakeShardProcess, _StubSpawner

_SEVEN_HOURS = 7 * 60 * 60

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_killed_verification_leaves_no_shard_root_behind_on_the_next_run": (
        "a folder without a stamp may belong to a person and keeps its files, so the folder of the "
        "killed run now carries the stamp that every run writes"
    ),
}


def _age(path: Path, seconds: int) -> None:
    stamp = time.time() - seconds
    os.utime(path, (stamp, stamp))


def _shard_root(parent: Path, name: str) -> Path:
    root = parent / name
    root.mkdir(mode=0o700, parents=True)
    shard = root / "shard-0"
    shard.mkdir(parents=True)
    (shard / "leftover.txt").write_text("x", encoding="utf-8")
    return root


def _run_one_shard() -> int:
    return test_suites_module.run_test_suites(
        cwd=Path.cwd(),
        spawner=_StubSpawner([_FakeShardProcess([0])]),
        file_discoverer=lambda _cwd: ("tests/test_alpha.py",),
        file_weigher=lambda _cwd, _path: 1,
        wait=lambda _seconds: None,
    )


def test_a_killed_verification_leaves_no_shard_root_behind_on_the_next_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "1")
    monkeypatch.setattr(test_suites_module, "REQUIRED_AUTO_INTEGRATE_E2E_FILES", ())
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    parent = tmp_path / "ralph-pytest-shards"
    abandoned = _shard_root(parent, "verification-abandoned")
    _stamp(abandoned, _owner_that_started(-1000.0))
    _age(abandoned / "shard-0", _SEVEN_HOURS)
    _age(abandoned, _SEVEN_HOURS)
    in_flight = _shard_root(parent, "verification-in-flight")

    assert _run_one_shard() == 0

    assert not abandoned.exists()
    assert in_flight.exists()


def test_a_shard_root_with_recent_shard_activity_is_kept(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "1")
    monkeypatch.setattr(test_suites_module, "REQUIRED_AUTO_INTEGRATE_E2E_FILES", ())
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    parent = tmp_path / "ralph-pytest-shards"
    long_running = _shard_root(parent, "verification-long-running")
    _age(long_running, _SEVEN_HOURS)

    assert _run_one_shard() == 0

    assert long_running.exists()


def test_each_shard_keeps_its_temporary_files_inside_its_own_shard_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "2")
    monkeypatch.setattr(test_suites_module, "REQUIRED_AUTO_INTEGRATE_E2E_FILES", ())
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    spawner = _StubSpawner([_FakeShardProcess([0]), _FakeShardProcess([0])])

    exit_code = test_suites_module.run_test_suites(
        cwd=Path.cwd(),
        spawner=spawner,
        file_discoverer=lambda _cwd: ("tests/test_alpha.py", "tests/test_bravo.py"),
        file_weigher=lambda _cwd, _path: 1,
        wait=lambda _seconds: None,
    )

    assert exit_code == 0
    for command, _cwd, env in spawner.calls:
        shard_root = Path(command[command.index("--basetemp") + 1]).parent
        assert Path(env["TMPDIR"]).is_relative_to(shard_root)


def _stamp(root: Path, owner: str, namespace: str | None = None) -> None:
    (root.parent / f".{root.name}.ralph-owner").write_text(owner, encoding="utf-8")
    (root.parent / f".{root.name}.ralph-owner-namespace").write_text(
        namespace or str(pid_namespace()), encoding="utf-8"
    )


def _owner_that_started(seconds_after_this_process: float) -> str:
    started = psutil.Process().create_time() + seconds_after_this_process
    return f"{os.getpid()} {started:.3f}"


def test_the_next_run_removes_only_folders_whose_owner_is_proven_dead(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "1")
    monkeypatch.setattr(test_suites_module, "REQUIRED_AUTO_INTEGRATE_E2E_FILES", ())
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    parent = tmp_path / "ralph-pytest-shards"
    dead = _shard_root(parent, "verification-dead")
    _stamp(dead, _owner_that_started(-1000.0))
    alive = _shard_root(parent, "verification-alive")
    _stamp(alive, _owner_that_started(0.0))
    _age(alive / "shard-0", _SEVEN_HOURS)
    _age(alive, _SEVEN_HOURS)
    unknown = _shard_root(parent, "verification-unknown")
    _stamp(unknown, "unreadable")
    unstamped = _shard_root(parent, "verification-unstamped")
    _stamp(parent / "verification-gone", _owner_that_started(-1000.0))

    assert _run_one_shard() == 0

    assert sorted(path.name for path in parent.iterdir()) == sorted(
        [
            alive.name,
            f".{alive.name}.ralph-owner",
            f".{alive.name}.ralph-owner-namespace",
            unknown.name,
            f".{unknown.name}.ralph-owner",
            f".{unknown.name}.ralph-owner-namespace",
            unstamped.name,
        ]
    )


def test_the_next_run_leaves_folders_of_another_user_alone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "1")
    monkeypatch.setattr(test_suites_module, "REQUIRED_AUTO_INTEGRATE_E2E_FILES", ())
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    parent = tmp_path / "ralph-pytest-shards"
    dead = _shard_root(parent, "verification-dead")
    _stamp(dead, _owner_that_started(-1000.0))
    old = _shard_root(parent, "verification-old")
    _age(old / "shard-0", _SEVEN_HOURS)
    _age(old, _SEVEN_HOURS)
    own_lstat = Path.lstat

    def lstat(path: Path) -> os.stat_result:
        status = own_lstat(path)
        if path not in {dead, old}:
            return status
        return os.stat_result((*status[:4], status.st_uid + 1, *status[5:]))

    monkeypatch.setattr(Path, "lstat", lstat)

    assert _run_one_shard() == 0

    assert dead.exists()
    assert old.exists()


@pytest.mark.parametrize("namespace", ["another container", None])
def test_only_the_six_hour_rule_applies_to_an_owner_whose_process_ids_are_not_ours(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    namespace: str | None,
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "1")
    monkeypatch.setattr(test_suites_module, "REQUIRED_AUTO_INTEGRATE_E2E_FILES", ())
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    parent = tmp_path / "ralph-pytest-shards"
    recent = _shard_root(parent, "verification-recent")
    old = _shard_root(parent, "verification-old")
    for root in (recent, old):
        _stamp(root, _owner_that_started(-1000.0), namespace)
        if namespace is None:
            (parent / f".{root.name}.ralph-owner-namespace").unlink()
    _age(old / "shard-0", _SEVEN_HOURS)
    _age(old, _SEVEN_HOURS)

    assert _run_one_shard() == 0

    assert recent.exists()
    assert not old.exists()


@pytest.mark.parametrize("stamped", [True, False])
def test_nothing_is_removed_through_a_link_in_place_of_the_parent_folder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stamped: bool,
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "1")
    monkeypatch.setattr(test_suites_module, "REQUIRED_AUTO_INTEGRATE_E2E_FILES", ())
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    elsewhere = tmp_path / "elsewhere"
    kept = _shard_root(elsewhere, "documents")
    _age(kept / "shard-0", _SEVEN_HOURS)
    _age(kept, _SEVEN_HOURS)
    if stamped:
        _stamp(kept, _owner_that_started(-1000.0))
    (tmp_path / "ralph-pytest-shards").symlink_to(elsewhere)

    assert _run_one_shard() == 0

    assert (kept / "shard-0" / "leftover.txt").exists()


def test_nothing_is_removed_from_a_parent_folder_of_another_user(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "1")
    monkeypatch.setattr(test_suites_module, "REQUIRED_AUTO_INTEGRATE_E2E_FILES", ())
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    parent = tmp_path / "ralph-pytest-shards"
    dead = _shard_root(parent, "verification-dead")
    _stamp(dead, _owner_that_started(-1000.0))
    own_lstat = Path.lstat

    def lstat(path: Path) -> os.stat_result:
        status = own_lstat(path)
        if path != parent:
            return status
        return os.stat_result((*status[:4], status.st_uid + 1, *status[5:]))

    monkeypatch.setattr(Path, "lstat", lstat)

    assert _run_one_shard() == 0

    assert dead.exists()
