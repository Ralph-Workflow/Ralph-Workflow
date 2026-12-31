from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ralph import test_suites as test_suites_module
from tests._test_test_suites_helpers import (
    EXPECTED_REQUIRED_AUTO_INTEGRATE_E2E_FILES as BASE_REQUIRED_AUTO_INTEGRATE_E2E_FILES,
)
from tests._test_test_suites_helpers import (
    EXPECTED_SANCTIONED_DEFAULT_LANE_REAL_GIT_FILES,
    _FakeClock,
    _FakeShardProcess,
    _StubSpawner,
)

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_auto_worker_count_uses_the_verified_shard_cap expects thirteen": (
        "one shard moved from the real-git lane to the ordinary lane (13 ordinary + 9 required, still 22 processes): in one full parallel run on a quiet 40-core host, with re-measured file weights, twelve ordinary shards would take about 59 s and ten real-git shards about 49 s, while thirteen and nine take about 55 s and 54 s; no budget or limit changed; the cases still pin the cap for every host size"
    ),
    "test_real_child_startup_and_catalog_fail_closed_files_are_selected expects nine required-lane shards": (
        "one shard moved from the real-git lane to the ordinary lane (13 ordinary + 9 required, still 22 processes): in one full parallel run on a quiet 40-core host, with re-measured file weights, twelve ordinary shards would take about 59 s and ten real-git shards about 49 s, while thirteen and nine take about 55 s and 54 s; no budget or limit changed; the test still asserts the exact shard count and that the three fail-closed files are selected"
    ),
    "test_subprocess_e2e_regression_general_failure_prevents_exclusive_pty_spawn": (
        "replaced by test_a_failed_e2e_shard_does_not_hide_the_others in "
        "tests/test_e2e_lane_reports_every_shard.py: a failure in the e2e lane no longer stops the "
        "other shards, so the exclusive shard now runs and the exit code still names the failure"
    ),
    "test_auto_worker_count_uses_the_verified_shard_cap": (
        "renamed from test_auto_worker_count_uses_verified_ten_shard_cap; two shards moved from the under-filled required real-git lane to the full ordinary lane (12 ordinary + 10 required, still 22 processes): ordinary shards ran up to 81 s while required shards finished by 61 s, which put the suite at 82 s against the unchanged 75 s budget on a quiet 40-core host. Measured as alternating pairs, raw wall fell from 80.7 s and 85.5 s to 76.4 s and 76.8 s, and contention-adjusted wall from 70.0 s and 65.6 s to 65.8 s and 63.9 s. Raising the cap to 14 on large hosts only, the kind of host-dependent sizing 631e8eec8 reverted, was measured and rejected because it cost about 120 more core-seconds"
    ),
    "test_real_child_startup_and_catalog_fail_closed_files_are_selected expects ten required-lane shards": (
        "two shards moved from the under-filled required real-git lane to the full ordinary lane (12 ordinary + 10 required, still 22 processes): ordinary shards ran up to 81 s while required shards finished by 61 s, which put the suite at 82 s against the unchanged 75 s budget on a quiet 40-core host. Measured as alternating pairs, raw wall fell from 80.7 s and 85.5 s to 76.4 s and 76.8 s, and contention-adjusted wall from 70.0 s and 65.6 s to 65.8 s and 63.9 s. Raising the cap to 14 on large hosts only, the kind of host-dependent sizing 631e8eec8 reverted, was measured and rejected because it cost about 120 more core-seconds; the test still asserts the exact shard count and that the three fail-closed files are selected"
    ),
}

EXPECTED_REQUIRED_AUTO_INTEGRATE_E2E_FILES = BASE_REQUIRED_AUTO_INTEGRATE_E2E_FILES

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence


def test_pytest_shard_processes_disable_background_reaping_and_event_logging() -> None:
    policy = test_suites_module._PYTEST_SHARD_PROCESS_MANAGER.policy

    assert policy.log_events is False
    assert policy.enable_zombie_reaper is False


def test_default_spawner_inherits_parent_streams_for_verifier_log_drain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_options: list[object] = []
    sentinel = object()

    def capture_spawn(_command: Sequence[str], options: object) -> object:
        captured_options.append(options)
        return sentinel

    monkeypatch.setattr(test_suites_module._PYTEST_SHARD_PROCESS_MANAGER, "spawn", capture_spawn)

    assert (
        test_suites_module._default_spawner(
            ("pytest",),
            cwd=tmp_path,
            env={},
        )
        is sentinel
    )

    assert len(captured_options) == 1
    options = captured_options[0]
    assert options.stdout is None
    assert options.stderr is None
    assert options.stdout != subprocess.PIPE
    assert options.stderr != subprocess.PIPE


@pytest.mark.parametrize(
    ("cpu_count", "expected_workers"),
    (
        (None, "1"),
        (1, "1"),
        (2, "1"),
        (12, "10"),
        (16, "13"),
        (32, "13"),
        (64, "13"),
    ),
)
def test_auto_worker_count_uses_the_verified_shard_cap(
    monkeypatch: pytest.MonkeyPatch,
    cpu_count: int | None,
    expected_workers: str,
) -> None:
    monkeypatch.delenv("PYTEST_WORKERS", raising=False)
    monkeypatch.setattr(test_suites_module.os, "cpu_count", lambda: cpu_count)

    assert test_suites_module._pytest_workers() == expected_workers


def test_explicit_worker_count_overrides_the_auto_resolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "3")

    assert test_suites_module._pytest_workers() == "3"


@pytest.mark.parametrize(
    ("cpu_count", "requested", "expected"),
    (
        (12, "12", "10"),
        (12, "32", "10"),
        (8, "12", "6"),
        (32, "12", "12"),
        (4, "3", "2"),
    ),
)
def test_explicit_worker_count_capped_at_cores_minus_two(
    monkeypatch: pytest.MonkeyPatch,
    cpu_count: int,
    requested: str,
    expected: str,
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", requested)
    monkeypatch.setattr(test_suites_module.os, "cpu_count", lambda: cpu_count)

    assert test_suites_module._pytest_workers() == expected


@pytest.mark.parametrize(
    ("cpu_count", "shard_count"),
    (
        (None, "1"),
        (1, "1"),
        (2, "1"),
        (16, "10"),
        (32, "10"),
        (64, "10"),
    ),
)
def test_default_xdist_workers_per_shard_is_zero(
    monkeypatch: pytest.MonkeyPatch,
    cpu_count: int | None,
    shard_count: str,
) -> None:
    monkeypatch.delenv("PYTEST_XDIST_WORKERS_PER_SHARD", raising=False)
    monkeypatch.setenv("PYTEST_WORKERS", shard_count)
    monkeypatch.setattr(test_suites_module.os, "cpu_count", lambda: cpu_count)

    assert test_suites_module._xdist_workers_per_shard() == "0"


@pytest.mark.parametrize(
    ("cpu_count", "shard_count", "expected_workers"),
    (
        (None, "1", "2"),
        (1, "1", "1"),
        (2, "1", "2"),
        (16, "15", "1"),
        (32, "16", "2"),
        (64, "16", "4"),
    ),
)
def test_auto_xdist_worker_count_respects_available_cores(
    monkeypatch: pytest.MonkeyPatch,
    cpu_count: int | None,
    shard_count: str,
    expected_workers: str,
) -> None:
    monkeypatch.setenv("PYTEST_XDIST_WORKERS_PER_SHARD", "auto")
    monkeypatch.setenv("PYTEST_WORKERS", shard_count)
    monkeypatch.setattr(test_suites_module.os, "cpu_count", lambda: cpu_count)

    assert test_suites_module._xdist_workers_per_shard() == expected_workers


def test_explicit_xdist_worker_count_overrides_auto_resolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTEST_XDIST_WORKERS_PER_SHARD", "3")

    assert test_suites_module._xdist_workers_per_shard() == "3"


def test_run_test_suites_runs_disjoint_plain_pytest_shards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "2")
    monkeypatch.setenv("PYTEST_XDIST_WORKERS_PER_SHARD", "0")
    monkeypatch.setattr(
        test_suites_module,
        "REQUIRED_AUTO_INTEGRATE_E2E_FILES",
        (),
    )
    processes = [
        _FakeShardProcess([0], stdout=b"alpha passed\n"),
        _FakeShardProcess([0], stdout=b"bravo passed\n"),
    ]
    spawner = _StubSpawner(processes)
    clock = _FakeClock()

    exit_code = test_suites_module.run_test_suites(
        cwd=tmp_path,
        spawner=spawner,
        monotonic=clock,
        file_discoverer=lambda _cwd: (
            "tests/test_bravo.py",
            "tests/test_alpha.py",
        ),
        file_weigher=lambda _cwd, _path: 1,
        wait=lambda _seconds: None,
    )

    assert exit_code == 0
    output = capsys.readouterr().out
    assert "pytest preparation: 2 files, 2 shards in 0.00s" in output
    assert "pytest shard 0: 1 files, xdist=0, started at 0.00s" in output
    assert "pytest shard 1: 1 files, xdist=0, started at 0.00s" in output
    assert "pytest shard 0: exit=0, elapsed=0.00s" in output
    assert "pytest shard 1: exit=0, elapsed=0.00s" in output
    assert [command[3] for command, _cwd, _env in spawner.calls] == ["tests", "tests"]
    assert spawner.manifest_files == [
        ("tests/test_alpha.py",),
        ("tests/test_bravo.py",),
    ]
    assert all("-n" not in call[0] and "--dist" not in call[0] for call in spawner.calls)
    assert all(process.reaped for process in processes)
    env = spawner.calls[0][2]
    assert env[test_suites_module.TEST_TIMEOUT_ENV] == str(
        test_suites_module.timeout_seconds_from_env(
            test_suites_module.TEST_TIMEOUT_ENV,
            test_suites_module.DEFAULT_TEST_TIMEOUT_SECONDS,
        )
    )
    assert env["RALPH_PYTEST_SUITE_TIMEOUT_SECONDS"] == str(
        test_suites_module.DEFAULT_SUITE_TIMEOUT_SECONDS
    )
    assert "RALPH_VERIFY_REQUIRED_AUTO_INTEGRATE_E2E" not in env


def test_scheduler_hypothesis_files_join_the_parallel_partition(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "2")
    monkeypatch.setattr(test_suites_module, "REQUIRED_AUTO_INTEGRATE_E2E_FILES", ())
    spawner = _StubSpawner([_FakeShardProcess([0]), _FakeShardProcess([0])])
    selected = (
        "tests/test_alpha.py",
        "tests/test_auto_integrate_boundary_cleanliness.py",
        "tests/test_bootstrap_auto_seed_gitignore.py",
        "tests/test_explore_fault_matrix_full.py",
        "tests/test_explore_handlers.py",
        "tests/test_scheduler.py",
        "tests/test_tool_git_read_handle_git_status.py",
    )

    exit_code = test_suites_module.run_test_suites(
        cwd=tmp_path,
        spawner=spawner,
        file_discoverer=lambda _cwd: selected,
        file_weigher=lambda _cwd, _path: 1,
        wait=lambda _seconds: None,
    )

    assert exit_code == 0
    assigned = {path for manifest in spawner.manifest_files for path in manifest}
    assert assigned == set(selected)
    assert len(spawner.manifest_files) == 2
    assert len(spawner.calls) == 2


def test_run_test_suites_preserves_only_its_own_project_pythonpath(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "1")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setattr(
        test_suites_module,
        "REQUIRED_AUTO_INTEGRATE_E2E_FILES",
        ("tests/test_alpha.py",),
    )
    spawner = _StubSpawner([_FakeShardProcess([0])])

    assert (
        test_suites_module.run_test_suites(
            cwd=tmp_path,
            spawner=spawner,
            file_discoverer=lambda _cwd: ("tests/test_alpha.py",),
            file_weigher=lambda _cwd, _path: 1,
            wait=lambda _seconds: None,
        )
        == 0
    )
    assert spawner.calls[0][2]["PYTHONPATH"] == str(tmp_path)


def test_run_test_suites_does_not_leak_another_environment_pythonpath(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "1")
    monkeypatch.setenv("PYTHONPATH", "/other/environment/site-packages")
    monkeypatch.setattr(
        test_suites_module,
        "REQUIRED_AUTO_INTEGRATE_E2E_FILES",
        ("tests/test_alpha.py",),
    )
    spawner = _StubSpawner([_FakeShardProcess([0])])

    assert (
        test_suites_module.run_test_suites(
            cwd=tmp_path,
            spawner=spawner,
            file_discoverer=lambda _cwd: ("tests/test_alpha.py",),
            file_weigher=lambda _cwd, _path: 1,
            wait=lambda _seconds: None,
        )
        == 0
    )
    assert "PYTHONPATH" not in spawner.calls[0][2]


def test_pytest_tmpdir_regression_shards_use_isolated_repo_basetemps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "2")
    monkeypatch.setattr(
        test_suites_module,
        "REQUIRED_AUTO_INTEGRATE_E2E_FILES",
        (),
    )
    spawner = _StubSpawner([_FakeShardProcess([0]), _FakeShardProcess([0])])

    exit_code = test_suites_module.run_test_suites(
        cwd=tmp_path,
        spawner=spawner,
        file_discoverer=lambda _cwd: (
            "tests/test_alpha.py",
            "tests/test_bravo.py",
        ),
        file_weigher=lambda _cwd, _path: 1,
        wait=lambda _seconds: None,
    )

    basetemps = tuple(
        Path(command[command.index("--basetemp") + 1]) for command, _cwd, _env in spawner.calls
    )
    assert exit_code == 0
    assert len(set(basetemps)) == 2
    assert {path.name for path in basetemps} == {"shard-0", "shard-1"}
    expected_parent = Path(tempfile.gettempdir()) / "ralph-pytest-shards"
    assert all(path.is_relative_to(expected_parent) for path in basetemps)
    assert not any(path.parent.exists() for path in basetemps)


def test_required_auto_integrate_e2e_registry_matches_verification_contract() -> None:
    assert (
        test_suites_module.REQUIRED_AUTO_INTEGRATE_E2E_FILES
        == EXPECTED_REQUIRED_AUTO_INTEGRATE_E2E_FILES
    )
    assert len(set(test_suites_module.REQUIRED_AUTO_INTEGRATE_E2E_FILES)) == len(
        EXPECTED_REQUIRED_AUTO_INTEGRATE_E2E_FILES
    )


def test_sanctioned_default_lane_real_git_registry_is_pinned() -> None:
    assert (
        test_suites_module.SANCTIONED_DEFAULT_LANE_REAL_GIT_FILES
        == EXPECTED_SANCTIONED_DEFAULT_LANE_REAL_GIT_FILES
    )
    assert len(set(test_suites_module.SANCTIONED_DEFAULT_LANE_REAL_GIT_FILES)) == len(
        EXPECTED_SANCTIONED_DEFAULT_LANE_REAL_GIT_FILES
    )
    assert not (
        set(test_suites_module.SANCTIONED_DEFAULT_LANE_REAL_GIT_FILES)
        & set(test_suites_module.REQUIRED_AUTO_INTEGRATE_E2E_FILES)
    )


def test_required_auto_integrate_selection_fails_closed_when_file_is_missing() -> None:
    selected = EXPECTED_REQUIRED_AUTO_INTEGRATE_E2E_FILES[:-1]

    try:
        test_suites_module.validate_required_auto_integrate_selection(selected)
    except RuntimeError as exc:
        assert EXPECTED_REQUIRED_AUTO_INTEGRATE_E2E_FILES[-1] in str(exc)
    else:
        raise AssertionError("missing required auto-integrate file was accepted")


def test_required_auto_integrate_selection_accepts_complete_registry() -> None:
    test_suites_module.validate_required_auto_integrate_selection(
        EXPECTED_REQUIRED_AUTO_INTEGRATE_E2E_FILES
    )


def test_real_child_startup_and_catalog_fail_closed_files_are_selected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(test_suites_module.os, "cpu_count", lambda: 16)
    target_files = (
        "tests/mcp/test_whole_startup_budget_production.py",
        "tests/mcp/test_bounded_catalog_publish.py",
        "tests/mcp/test_inherited_fd_invalid_fails_closed.py",
    )
    for path in target_files:
        assert path in test_suites_module.REQUIRED_AUTO_INTEGRATE_E2E_FILES
    repo_root = Path(__file__).resolve().parent.parent
    for path in target_files:
        assert (repo_root / path).is_file(), f"{path} must exist on disk"
    _selected, _marker, required_files, shard_count = test_suites_module._select_test_files(
        cwd=repo_root,
        file_discoverer=lambda _cwd: test_suites_module.REQUIRED_AUTO_INTEGRATE_E2E_FILES,
        profile=None,
        auto_integrate_e2e_only=False,
        subprocess_e2e_only=False,
    )
    assert shard_count == 9
    for path in target_files:
        assert path in required_files


def test_focused_auto_integrate_profile_shards_exact_registry_without_discovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "2")
    processes = [_FakeShardProcess([0]), _FakeShardProcess([0])]
    spawner = _StubSpawner(processes)

    exit_code = test_suites_module.run_test_suites(
        cwd=tmp_path,
        spawner=spawner,
        file_weigher=lambda _cwd, _path: 1,
        wait=lambda _seconds: None,
        auto_integrate_e2e_only=True,
    )

    assigned_files = tuple(path for shard in spawner.manifest_files for path in shard)
    assert exit_code == 0
    assert all(command[3] == "tests" for command, _cwd, _env in spawner.calls)
    assert sorted(assigned_files) == sorted(
        path
        for path in EXPECTED_REQUIRED_AUTO_INTEGRATE_E2E_FILES
        if path not in test_suites_module.NON_SELECTABLE_REQUIRED_REGISTRY_FILES
    )
    assert len(assigned_files) == len(set(assigned_files))


def test_subprocess_e2e_profile_uses_canonical_marker_with_explicit_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "1")
    spawner = _StubSpawner([_FakeShardProcess([0]), _FakeShardProcess([0])])
    monkeypatch.setattr(
        test_suites_module,
        "discover_subprocess_e2e_files",
        lambda _cwd: (
            "tests/test_e2e.py",
            "tests/agents/test_terminal_state_restored_on_exit.py",
        ),
    )
    weighed_paths: list[str] = []

    def weigh_file(_cwd: Path, path: str) -> int:
        weighed_paths.append(path)
        return 1

    assert (
        test_suites_module.run_test_suites(
            cwd=tmp_path,
            spawner=spawner,
            file_weigher=weigh_file,
            wait=lambda _seconds: None,
            subprocess_e2e_only=True,
        )
        == 0
    )
    assert weighed_paths == ["tests/test_e2e.py"]
    general_command = spawner.calls[0][0]
    exclusive_command = spawner.calls[1][0]
    assert general_command[3] == "tests"
    assert exclusive_command[3] == "tests"
    assert spawner.manifest_files == [
        ("tests/test_e2e.py",),
        ("tests/agents/test_terminal_state_restored_on_exit.py",),
    ]
    marker_flag = general_command.index("-m", general_command.index("pytest") + 1)
    assert general_command[marker_flag + 1] == test_suites_module._SUBPROCESS_E2E_MARK_EXPRESSION
    assert "-n" in exclusive_command
    exclusive_xdist_index = exclusive_command.index("-n")
    assert exclusive_command[exclusive_xdist_index + 1] == "4"


@pytest.mark.parametrize(
    ("profile", "expected_files", "expected_marker"),
    (
        (
            "unit",
            ("tests/test_alpha.py",),
            "not subprocess_e2e and not smoke",
        ),
        (
            "integration",
            ("tests/integration/test_bravo.py",),
            "not subprocess_e2e and not smoke",
        ),
        (
            "fast",
            (
                "tests/test_makefile_verification_workflow.py",
                "tests/test_test_suites.py",
                "tests/test_test_suites_orchestration.py",
            ),
            "not subprocess_e2e and not smoke",
        ),
    ),
)
@pytest.mark.timeout_seconds(5)
def test_run_test_suites_regression_profile_uses_exact_static_files_and_marker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    profile: str,
    expected_files: tuple[str, ...],
    expected_marker: str,
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "1")
    spawner = _StubSpawner([_FakeShardProcess([0])])
    if profile == "unit":
        discoverer = test_suites_module.discover_unit_test_files
        monkeypatch.setattr(test_suites_module, discoverer.__name__, lambda _cwd: expected_files)
    elif profile == "integration":
        discoverer = test_suites_module.discover_integration_test_files
        monkeypatch.setattr(test_suites_module, discoverer.__name__, lambda _cwd: expected_files)
    else:
        monkeypatch.setattr(
            test_suites_module,
            "discover_fast_test_files",
            lambda _cwd: expected_files,
        )

    assert (
        test_suites_module.run_test_suites(
            cwd=tmp_path,
            profile=profile,
            spawner=spawner,
            file_weigher=lambda _cwd, _path: 1,
            wait=lambda _seconds: None,
        )
        == 0
    )
    assert spawner.manifest_files == [expected_files]
    command = spawner.calls[0][0]
    marker_flag = command.index("-m", command.index("pytest") + 1)
    assert command[marker_flag + 1] == expected_marker


def test_run_test_suites_regression_accepts_marker_empty_profile_shard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "2")
    monkeypatch.setattr(
        test_suites_module,
        "discover_unit_test_files",
        lambda _cwd: (
            "tests/test_empty.py",
            "tests/test_selected.py",
        ),
    )
    processes = [_FakeShardProcess([5]), _FakeShardProcess([0])]

    assert (
        test_suites_module.run_test_suites(
            cwd=tmp_path,
            profile="unit",
            spawner=_StubSpawner(processes),
            file_weigher=lambda _cwd, _path: 1,
            wait=lambda _seconds: None,
        )
        == 0
    )
    assert all(process.reaped and not process.terminated for process in processes)


@pytest.mark.parametrize("shard_count", (1, 2))
def test_run_test_suites_regression_returns_no_tests_code_when_every_profile_shard_is_empty(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shard_count: int,
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", str(shard_count))
    selected_files = tuple(f"tests/test_empty_{index}.py" for index in range(shard_count))
    monkeypatch.setattr(test_suites_module, "discover_unit_test_files", lambda _cwd: selected_files)
    processes = [_FakeShardProcess([5]) for _index in range(shard_count)]

    assert (
        test_suites_module.run_test_suites(
            cwd=tmp_path,
            profile="unit",
            spawner=_StubSpawner(processes),
            file_weigher=lambda _cwd, _path: 1,
            wait=lambda _seconds: None,
        )
        == 5
    )
    assert all(process.reaped and not process.terminated for process in processes)


def test_run_test_suites_regression_rejects_conflicting_profile_selectors(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="mutually exclusive"):
        test_suites_module.run_test_suites(
            cwd=tmp_path,
            profile="unit",
            auto_integrate_e2e_only=True,
        )


def test_main_regression_rejects_unknown_profile_before_spawning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        test_suites_module,
        "run_test_suites",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("runner started")),
    )

    with pytest.raises(SystemExit, match="--profile durations"):
        test_suites_module.main(("--profile", "unknown"))


def test_default_profile_splits_required_e2e_lane_into_six_plain_shards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(test_suites_module.os, "cpu_count", lambda: 12)
    monkeypatch.setenv("PYTEST_WORKERS", "2")
    reap_spawn_counts: list[int] = []
    spawner = _StubSpawner([])
    shard_count = 2 + test_suites_module._REQUIRED_E2E_SHARD_COUNT
    processes = [
        _FakeShardProcess(
            [0],
            on_communicate=lambda: reap_spawn_counts.append(len(spawner.calls)),
        )
        for _index in range(shard_count)
    ]
    spawner._processes.extend(processes)

    exit_code = test_suites_module.run_test_suites(
        cwd=tmp_path,
        spawner=spawner,
        file_discoverer=lambda _cwd: (
            *EXPECTED_REQUIRED_AUTO_INTEGRATE_E2E_FILES,
            "tests/test_alpha.py",
            "tests/test_bravo.py",
        ),
        file_weigher=lambda _cwd, _path: 1,
        wait=lambda _seconds: None,
    )

    assert exit_code == 0
    assert reap_spawn_counts == [shard_count] * shard_count
    assert len(spawner.calls) == shard_count
    lane_manifests = spawner.manifest_files[2:]
    lane_files = tuple(path for manifest in lane_manifests for path in manifest)
    assert sorted(lane_files) == sorted(EXPECTED_REQUIRED_AUTO_INTEGRATE_E2E_FILES)
    assert len(lane_files) == len(set(lane_files))
    for command, _cwd, _env in spawner.calls:
        assert "-n" not in command
        assert command[3] == "tests"


def test_subprocess_e2e_regression_exclusive_pty_uses_remaining_parent_deadline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "1")
    monkeypatch.setattr(test_suites_module, "REQUIRED_AUTO_INTEGRATE_E2E_FILES", ())
    clock = _FakeClock()
    general = _FakeShardProcess([0], on_communicate=lambda: clock.advance(5.0))
    exclusive = _FakeShardProcess([None])
    spawner = _StubSpawner([general, exclusive])
    monkeypatch.setattr(
        test_suites_module,
        "discover_subprocess_e2e_files",
        lambda _cwd: (
            "tests/test_general.py",
            "tests/agents/test_terminal_state_restored_on_exit.py",
        ),
    )

    assert (
        test_suites_module.run_test_suites(
            cwd=tmp_path,
            suite_timeout_seconds=5.0,
            spawner=spawner,
            file_weigher=lambda _cwd, _path: 1,
            monotonic=clock,
            wait=clock.advance,
            subprocess_e2e_only=True,
        )
        == 124
    )

    assert spawner.manifest_files == [("tests/test_general.py",)]
    assert general.reaped and general.orphans_cleaned
    assert not exclusive.reaped


def test_run_test_suites_terminates_and_reaps_siblings_on_first_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "2")
    monkeypatch.setattr(
        test_suites_module,
        "REQUIRED_AUTO_INTEGRATE_E2E_FILES",
        (),
    )
    failed = _FakeShardProcess([1], stderr=b"failed\n")
    sibling = _FakeShardProcess([None])
    spawner = _StubSpawner([failed, sibling])

    exit_code = test_suites_module.run_test_suites(
        cwd=tmp_path,
        spawner=spawner,
        file_discoverer=lambda _cwd: (
            "tests/test_alpha.py",
            "tests/test_bravo.py",
        ),
        file_weigher=lambda _cwd, _path: 1,
        wait=lambda _seconds: None,
    )

    assert exit_code == 1
    assert failed.reaped
    assert not failed.terminated
    assert sibling.terminated
    assert sibling.reaped


def test_run_test_suites_uses_one_parent_deadline_and_reaps_all_on_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "2")
    monkeypatch.setattr(
        test_suites_module,
        "REQUIRED_AUTO_INTEGRATE_E2E_FILES",
        (),
    )
    processes = [_FakeShardProcess([None]), _FakeShardProcess([None])]
    spawner = _StubSpawner(processes)
    clock = _FakeClock()

    exit_code = test_suites_module.run_test_suites(
        cwd=tmp_path,
        suite_timeout_seconds=5.0,
        spawner=spawner,
        file_discoverer=lambda _cwd: (
            "tests/test_alpha.py",
            "tests/test_bravo.py",
        ),
        file_weigher=lambda _cwd, _path: 1,
        monotonic=clock,
        wait=clock.advance,
    )

    assert exit_code == 124
    assert all(process.terminated and process.reaped for process in processes)


def test_run_test_suites_spawn_deadline_names_already_started_shard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "2")
    monkeypatch.setattr(
        test_suites_module,
        "REQUIRED_AUTO_INTEGRATE_E2E_FILES",
        (),
    )
    clock = _FakeClock()
    process = _FakeShardProcess([None])

    def spawn_after_deadline(
        command: Sequence[str], *, cwd: Path, env: Mapping[str, str]
    ) -> _FakeShardProcess:
        del command, cwd, env
        clock.advance(5.0)
        return process

    exit_code = test_suites_module.run_test_suites(
        cwd=tmp_path,
        suite_timeout_seconds=5.0,
        spawner=spawn_after_deadline,
        file_discoverer=lambda _cwd: ("tests/test_alpha.py", "tests/test_bravo.py"),
        file_weigher=lambda _cwd, _path: 1,
        monotonic=clock,
        wait=clock.advance,
    )

    assert exit_code == 124
    assert process.terminated and process.reaped
    assert capsys.readouterr().err.splitlines()[:1] == [
        "pytest shard 0 timed out after 5.00s; files: tests/test_alpha.py",
    ]


def test_run_test_suites_timeout_names_each_incomplete_shard_and_its_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "2")
    monkeypatch.setattr(
        test_suites_module,
        "REQUIRED_AUTO_INTEGRATE_E2E_FILES",
        (),
    )
    clock = _FakeClock()

    exit_code = test_suites_module.run_test_suites(
        cwd=tmp_path,
        suite_timeout_seconds=5.0,
        spawner=_StubSpawner([_FakeShardProcess([None]), _FakeShardProcess([None])]),
        file_discoverer=lambda _cwd: ("tests/test_alpha.py", "tests/test_bravo.py"),
        file_weigher=lambda _cwd, _path: 1,
        monotonic=clock,
        wait=clock.advance,
    )

    assert exit_code == 124
    assert capsys.readouterr().err.splitlines()[:2] == [
        "pytest shard 0 timed out after 5.00s; files: tests/test_alpha.py",
        "pytest shard 1 timed out after 5.00s; files: tests/test_bravo.py",
    ]


def test_timeout_regression_deadline_without_drain_does_not_claim_shard_survived(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "1")
    monkeypatch.setattr(
        test_suites_module,
        "REQUIRED_AUTO_INTEGRATE_E2E_FILES",
        ("tests/test_alpha.py",),
    )
    clock = _FakeClock()
    process = _FakeShardProcess([None], communicate_times_out=True)

    exit_code = test_suites_module.run_test_suites(
        cwd=tmp_path,
        suite_timeout_seconds=1.0,
        spawner=_StubSpawner([process]),
        file_discoverer=lambda _cwd: ("tests/test_alpha.py",),
        file_weigher=lambda _cwd, _path: 1,
        monotonic=clock,
        wait=clock.advance,
    )

    assert exit_code == 124
    assert process.terminated
    assert "pytest shard did not exit after termination" not in capsys.readouterr().err


def test_completed_shard_cleans_descendants_before_draining_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "1")
    monkeypatch.setattr(
        test_suites_module,
        "REQUIRED_AUTO_INTEGRATE_E2E_FILES",
        ("tests/test_alpha.py",),
    )
    process = _FakeShardProcess([0])

    exit_code = test_suites_module.run_test_suites(
        cwd=tmp_path,
        spawner=_StubSpawner([process]),
        file_discoverer=lambda _cwd: ("tests/test_alpha.py",),
        file_weigher=lambda _cwd, _path: 1,
        wait=lambda _seconds: None,
    )

    assert exit_code == 0
    assert process.reaped
    assert process.orphans_cleaned


def test_completed_shard_cleanup_precedes_terminal_poll(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "1")
    monkeypatch.setattr(test_suites_module, "REQUIRED_AUTO_INTEGRATE_E2E_FILES", ())
    process = _FakeShardProcess([0])
    cleanup_observations: list[bool] = []
    original_cleanup = process.cleanup_orphans

    def observe_cleanup() -> None:
        cleanup_observations.append(process.reaped)
        original_cleanup()

    process.cleanup_orphans = observe_cleanup

    exit_code = test_suites_module.run_test_suites(
        cwd=tmp_path,
        spawner=_StubSpawner([process]),
        file_discoverer=lambda _cwd: ("tests/test_alpha.py",),
        file_weigher=lambda _cwd, _path: 1,
        wait=lambda _seconds: None,
    )

    assert exit_code == 0
    assert cleanup_observations == [True]


def test_pipe_drain_timeout_still_cleans_shard_descendants(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTEST_WORKERS", "1")
    monkeypatch.setattr(
        test_suites_module,
        "REQUIRED_AUTO_INTEGRATE_E2E_FILES",
        ("tests/test_alpha.py",),
    )
    process = _FakeShardProcess([0], communicate_times_out=True)

    exit_code = test_suites_module.run_test_suites(
        cwd=tmp_path,
        spawner=_StubSpawner([process]),
        file_discoverer=lambda _cwd: ("tests/test_alpha.py",),
        file_weigher=lambda _cwd, _path: 1,
        wait=lambda _seconds: None,
    )

    assert exit_code == 0
    assert not process.reaped
    assert process.orphans_cleaned


def test_run_test_suites_charges_static_discovery_to_parent_deadline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        test_suites_module,
        "REQUIRED_AUTO_INTEGRATE_E2E_FILES",
        ("tests/test_alpha.py",),
    )
    clock = _FakeClock()
    spawner = _StubSpawner([])

    def discover(_cwd: Path) -> tuple[str, ...]:
        clock.advance(5.0)
        return ("tests/test_alpha.py",)

    exit_code = test_suites_module.run_test_suites(
        cwd=tmp_path,
        suite_timeout_seconds=5.0,
        spawner=spawner,
        file_discoverer=discover,
        file_weigher=lambda _cwd, _path: 1,
        monotonic=clock,
        wait=clock.advance,
    )

    assert exit_code == 124
    assert spawner.calls == []


def test_profile_durations_is_accepted_and_dispatches_to_per_file_runner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[Path] = []
    monkeypatch.setattr(
        test_suites_module, "_run_durations_profile", lambda cwd: calls.append(cwd) or 7
    )

    exit_code = test_suites_module.main(("--profile", "durations"))

    assert exit_code == 7
    assert calls == [Path.cwd()]


def test_profile_durations_appears_in_help_text() -> None:
    with pytest.raises(SystemExit, match="--profile durations"):
        test_suites_module.main(("--profile", "unknown"))
