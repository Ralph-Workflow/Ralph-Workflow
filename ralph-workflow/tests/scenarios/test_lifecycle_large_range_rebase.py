from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.agents.timeout_clock import FakeClock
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
    "test_fifty_commit_twenty_conflict_rebase_uses_the_two_commit_budget": (
        "the fixture builds the real range: 50 commits of which 20 conflict; every "
        "conflicting stop is handed to the resolver, so the drive needs at least "
        "20 resolver launches; the same observable: a progressing conflict rebase "
        "beyond the two-commit design point completes under scenario_config without "
        "hitting a stop, round, attempt or time cap"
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


def test_fifty_commit_twenty_conflict_rebase_uses_the_two_commit_budget(tmp_git_repo: Path) -> None:
    clock = FakeClock()
    feature_sha = _large_conflicted_range(
        tmp_git_repo,
        commits=_LARGE_RANGE_COMMITS,
        conflicts=_LARGE_RANGE_CONFLICTS,
    )
    target_before = _rev_parse(tmp_git_repo, "main")
    run = _drive(
        tmp_git_repo,
        config=scenario_config(),
        resolver=_FastAgentRunner(clock=clock),
        clock=clock,
    )
    assert run.error is None, f"large finite work must not crash: {run.error}"
    assert run.resolver_launches >= _LARGE_RANGE_CONFLICTS, (
        f"every one of the {_LARGE_RANGE_CONFLICTS} conflicting stops must reach the "
        "resolver: a progressing conflict rebase beyond the two-commit design point "
        "must not hit a stop, round, attempt or time cap"
    )
    _assert_content_equivalence(
        tmp_git_repo,
        contract="large finite work must reach the target with the same configuration as two commits",
        feature=feature_sha,
        source_refs=(target_before,),
    )
