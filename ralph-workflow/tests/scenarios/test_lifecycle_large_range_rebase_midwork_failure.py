from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from ralph.agents.timeout_clock import FakeClock
from ralph.pipeline.auto_integrate_record import record_path
from tests._scenario_harness import scenario_config
from tests.scenarios.test_lifecycle_fault_injection import (
    _LARGE_RANGE_COMMITS,
    _LARGE_RANGE_CONFLICTS,
    _REPO_CACHE,
    _assert_content_equivalence,
    _drive,
    _FastAgentRunner,
    _large_conflicted_range,
    _rev_parse,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_fifty_commit_twenty_conflict_rebase_survives_midwork_agent_failure": (
        "the fixture builds the real range: 50 commits of which 20 conflict; the "
        "mid-work failure fires at launch 11 (conflicts // 2 + 1), the first drive "
        "completes 10 stops before the failing launch, and after the shared "
        "cooldown the continuation finishes the remaining stops without redoing a "
        "finished one: 21 launches and 20 completed stops in total"
    ),
    "moved from tests/scenarios/test_lifecycle_fault_injection.py": (
        "this 20 s large-range test moved unchanged into its own file so the required "
        "real-git lane can place it in its own shard; the fault-injection file was the "
        "make verify critical path at about 60 s of serial tests"
    ),
}

pytestmark = [
    pytest.mark.subprocess_e2e,
    pytest.mark.required_auto_integrate_e2e,
    pytest.mark.timeout_seconds(30),
]


@pytest.fixture(autouse=True)
def _close_repo_cache() -> Iterator[None]:
    yield
    while _REPO_CACHE:
        _path, repo = _REPO_CACHE.popitem()
        repo.close()


def test_fifty_commit_twenty_conflict_rebase_survives_midwork_agent_failure(
    tmp_git_repo: Path,
) -> None:
    clock = FakeClock()
    feature_sha = _large_conflicted_range(
        tmp_git_repo,
        commits=_LARGE_RANGE_COMMITS,
        conflicts=_LARGE_RANGE_CONFLICTS,
    )
    target_before = _rev_parse(tmp_git_repo, "main")
    fail_at_launch = _LARGE_RANGE_CONFLICTS // 2 + 1
    runner = _FastAgentRunner(fail_at_launch=fail_at_launch, clock=clock)
    run1 = _drive(tmp_git_repo, config=scenario_config(), resolver=runner, clock=clock)
    assert run1.error is None, f"large finite work must survive one resolver failure: {run1.error}"
    assert runner.launches == fail_at_launch
    assert len(runner.completed_stops) == fail_at_launch - 1

    durable = record_path(tmp_git_repo)
    assert durable.exists(), "the shared rebase state must be durably observable"
    record_data = json.loads(durable.read_text(encoding="utf-8"))
    gate_key = record_data.get("resolution_gate_key")
    assert gate_key is not None and gate_key[1] == [], (
        "shared cooldown must empty eligible agents in gate key"
    )

    clock.advance(3600.0)
    run2 = _drive(tmp_git_repo, config=scenario_config(), resolver=runner, clock=clock)
    assert run2.error is None, f"continuation must succeed: {run2.error}"
    assert runner.launches == _LARGE_RANGE_CONFLICTS + 1
    assert len(runner.completed_stops) == _LARGE_RANGE_CONFLICTS
    _assert_content_equivalence(
        tmp_git_repo,
        contract="large finite work with a mid-work agent failure must still land",
        feature=feature_sha,
        source_refs=(target_before,),
    )
