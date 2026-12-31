from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph import test_suites as test_suites_module
from tests._test_test_suites_helpers import (
    EXPECTED_REQUIRED_AUTO_INTEGRATE_E2E_FILES as BASE_REQUIRED_AUTO_INTEGRATE_E2E_FILES,
)
from tests._test_test_suites_helpers import (
    _FakeShardProcess,
    _StubSpawner,
)

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_real_git_lane_shards_are_capped_by_the_host_cores expects the nine-shard lane": (
        "one shard moved from the real-git lane to the ordinary lane (13 ordinary + 9 required, still 22 processes): in one full parallel run on a quiet 40-core host, with re-measured file weights, twelve ordinary shards would take about 59 s and ten real-git shards about 49 s, while thirteen and nine take about 55 s and 54 s; no budget or limit changed; the cases still prove the lane is capped by the host cores (1, 4, 6 and 8 cores) and by the shard count on larger hosts (12 and 40 cores give 9)"
    ),
    "test_real_git_lane_shards_are_capped_by_the_host_cores expects the ten-shard lane": (
        "two shards moved to the full ordinary lane (12 ordinary + 10 required, still 22 processes) because ordinary shards ran up to 81 s while required shards finished by 61 s, which put the suite at 82 s against the unchanged 75 s budget on a quiet 40-core host; the cases still prove the lane is capped by the host cores (1, 4, 6 and 8 cores) and by the shard count on larger hosts (12 and 40 cores give 10)"
    ),
}

EXPECTED_REQUIRED_AUTO_INTEGRATE_E2E_FILES = BASE_REQUIRED_AUTO_INTEGRATE_E2E_FILES

if TYPE_CHECKING:
    from pathlib import Path


def _dedicated_lane_shard_count(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cpu_count: int | None,
    expected_shards: int,
) -> int:
    monkeypatch.setenv("PYTEST_WORKERS", "1")
    monkeypatch.setattr(test_suites_module.os, "cpu_count", lambda: cpu_count)
    spawner = _StubSpawner([_FakeShardProcess([0]) for _index in range(1 + expected_shards)])

    exit_code = test_suites_module.run_test_suites(
        cwd=tmp_path,
        spawner=spawner,
        file_discoverer=lambda _cwd: (
            *EXPECTED_REQUIRED_AUTO_INTEGRATE_E2E_FILES,
            "tests/test_alpha.py",
        ),
        file_weigher=lambda _cwd, _path: 1,
        wait=lambda _seconds: None,
    )

    assert exit_code == 0
    lane_manifests = spawner.manifest_files[1:]
    lane_files = tuple(path for manifest in lane_manifests for path in manifest)
    assert sorted(lane_files) == sorted(EXPECTED_REQUIRED_AUTO_INTEGRATE_E2E_FILES)
    assert len(lane_files) == len(set(lane_files))
    return len(lane_manifests)


@pytest.mark.parametrize(
    ("cpu_count", "expected_shards"),
    ((None, 1), (1, 1), (4, 4), (6, 6), (8, 8), (12, 9), (40, 9)),
)
def test_real_git_lane_shards_are_capped_by_the_host_cores(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cpu_count: int | None,
    expected_shards: int,
) -> None:
    assert (
        _dedicated_lane_shard_count(tmp_path, monkeypatch, cpu_count, expected_shards)
        == expected_shards
    )
