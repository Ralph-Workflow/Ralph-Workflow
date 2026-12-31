from __future__ import annotations

import pytest

from ralph.project_policy import refreshed_measurement_facts, volatile_citations_in_added_lines

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_analysis_prompt_lists_volatile_citations_committed_this_cycle": (
        "the code under test is removed: in the default pipeline the commit had already removed "
        "the start of the cycle; the commit review makes both checks for the policy documents"
    ),
    "test_analysis_prompt_omits_the_cue_when_the_cycle_adds_no_volatile_citation": (
        "the code under test is removed: in the default pipeline the commit had already removed "
        "the start of the cycle; the commit review makes both checks for the policy documents"
    ),
    "test_analysis_prompt_lists_a_budget_figure_the_cycle_re_recorded": (
        "the code under test is removed: in the default pipeline the commit had already removed "
        "the start of the cycle; the commit review makes both checks for the policy documents"
    ),
}

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(8)]

_DIFF = """diff --git a/script/verify/profiles.ts b/script/verify/profiles.ts
--- a/script/verify/profiles.ts
+++ b/script/verify/profiles.ts
@@ -1 +1 @@
-// blocker cites tmp/verify-stages.ndjson:22969
+// blocker cites tmp/verify-stages.ndjson:23262
diff --git a/src/app.ts b/src/app.ts
--- a/src/app.ts
+++ b/src/app.ts
@@ -0,0 +1 @@
+export const app = 1; // see src/util.ts:12
"""


def test_only_added_lines_are_scanned_and_attributed_to_their_file() -> None:
    assert volatile_citations_in_added_lines(_DIFF) == [
        "script/verify/profiles.ts: tmp/verify-stages.ndjson:23262"
    ]


_REMEASURE_DIFF = """diff --git a/docs/ralph-workflow-policy/verification-policy.md b/docs/ralph-workflow-policy/verification-policy.md
--- a/docs/ralph-workflow-policy/verification-policy.md
+++ b/docs/ralph-workflow-policy/verification-policy.md
@@ -10 +10 @@
-RALPH-FACT: verification_budget_overage: excess: 0s (184.3s charged vs the 270.0s allowance)
+RALPH-FACT: verification_budget_overage: excess: 0s (238.857s charged vs the 270.0s allowance)
@@ -20 +20 @@
-RALPH-FACT: gate_order: lint, types, tests
+RALPH-FACT: gate_order: lint, types, tests, e2e
"""


def test_a_refreshed_budget_measurement_is_reported_but_other_facts_are_not() -> None:
    assert refreshed_measurement_facts(_REMEASURE_DIFF) == [
        "docs/ralph-workflow-policy/verification-policy.md: verification_budget_overage"
    ]


def test_a_newly_recorded_measurement_is_not_a_refresh() -> None:
    diff = (
        "diff --git a/p.md b/p.md\n--- a/p.md\n+++ b/p.md\n@@ -0,0 +1 @@\n"
        "+RALPH-FACT: verification_cost_floor: 12s measured 2026-11-26\n"
    )

    assert refreshed_measurement_facts(diff) == []


def test_the_developer_is_told_before_editing_not_to_re_record_one_runs_timing() -> None:
    from ralph.prompts.template_registry import load_partial_templates, packaged_template_root

    partials = load_partial_templates([packaged_template_root()])
    source = next(
        text for key, text in partials.items() if key.endswith("_verification_commitments")
    )

    assert "re-record one run's timing" in source
    assert "replace the check's oracle" in source
