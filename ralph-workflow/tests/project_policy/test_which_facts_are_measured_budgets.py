from __future__ import annotations

import pytest

from ralph.project_policy import refreshed_measurement_facts

_POLICY = "docs/ralph-workflow-policy/some-policy.md"


def _kept(key: str) -> list[str]:
    return refreshed_measurement_facts(
        f"--- a/{_POLICY}\n+++ b/{_POLICY}\n@@ -1 +1 @@\n"
        f"-RALPH-FACT: {key}: RALPH-PENDING (assumed 2026-12-30); review trigger: once known\n"
        f"+RALPH-FACT: {key}: resolved\n"
    )


@pytest.mark.parametrize(
    "key", ["theme_and_state_render_coverage", "minimum_test_coverage", "breach_response"]
)
def test_a_fact_that_only_looks_like_a_measured_one_can_be_resolved(key: str) -> None:
    assert _kept(key) == []


@pytest.mark.parametrize(
    "key",
    [
        "suite_time_budget",
        "suite_budget_status",
        "browser_budget_seconds",
        "verification_cost_floor",
        "verification_budget_overage",
        "verification_budget_known_breach",
        "performance_budget",
        "sli_slo_and_error_budget",
        "time_budgets",
    ],
)
def test_a_measured_or_chosen_budget_is_still_kept(key: str) -> None:
    assert _kept(key) == [f"{_POLICY}: {key}"]
