from __future__ import annotations

import pytest

from ralph.mcp.artifacts.markdown import parse_and_validate
from ralph.mcp.artifacts.markdown.registry import get_spec


def _dev_request_changes(finding: str) -> str:
    return f"""---
type: development_analysis_decision
status: request_changes
---

## Summary
- [SUM-1] One criterion is not met.

## What Came Up Short
- [DA-001] {finding}

## Criterion Verdicts
- [DA-001] {finding}
"""


def test_valid_request_changes_with_remaining_work_is_accepted() -> None:
    finding = (
        "Criterion: tests pass. Expected observation: focused test passes. "
        "Verdict: not met. Evidence: `pytest -q` fails. Location: tests/test_foo.py. "
        "Remaining work: add the missing edge-case test to tests/test_foo.py."
    )
    content, diagnostics = parse_and_validate(
        _dev_request_changes(finding), get_spec("development_analysis_decision")
    )
    assert diagnostics == []
    assert content["status"] == "request_changes"


def test_completed_decision_is_accepted() -> None:
    document = """---
type: development_analysis_decision
status: completed
---

## Summary
- [SUM-1] All criteria met.

## Criterion Verdicts
- [DA-001] Criterion: tests pass. Expected observation: focused test passes. Verdict: met. Evidence: `pytest -q` passes. Location: tests/test_foo.py.
"""
    content, diagnostics = parse_and_validate(document, get_spec("development_analysis_decision"))
    assert diagnostics == []
    assert content["status"] == "completed"


def test_failed_decision_is_accepted() -> None:
    document = """---
type: development_analysis_decision
status: failed
---

## Summary
- [SUM-1] A criterion is not evaluable.

## What Came Up Short
- [DA-001] Criterion: tests pass. Expected observation: focused test passes. Verdict: not evaluable. Evidence: cannot determine. Location: tests/test_foo.py.

## Criterion Verdicts
- [DA-001] Criterion: tests pass. Expected observation: focused test passes. Verdict: not evaluable. Evidence: cannot determine. Location: tests/test_foo.py.
"""
    _content, diagnostics = parse_and_validate(document, get_spec("development_analysis_decision"))
    assert diagnostics == []


def test_request_changes_missing_remaining_work_is_accepted() -> None:
    finding = (
        "Criterion: tests pass. Expected observation: focused test passes. "
        "Verdict: not met. Evidence: `pytest -q` fails. Location: tests/test_foo.py."
    )
    content, diagnostics = parse_and_validate(
        _dev_request_changes(finding), get_spec("development_analysis_decision")
    )
    assert diagnostics == []
    assert content["status"] == "request_changes"


def test_request_changes_with_placeholder_location_is_accepted() -> None:
    finding = (
        "Criterion: tests pass. Expected observation: focused test passes. "
        "Verdict: not met. Evidence: `pytest -q` fails. Location: unknown. "
        "Remaining work: add the missing test."
    )
    content, diagnostics = parse_and_validate(
        _dev_request_changes(finding), get_spec("development_analysis_decision")
    )
    assert diagnostics == []
    assert content["status"] == "request_changes"


def test_request_changes_without_criterion_or_plan_ref_is_accepted() -> None:
    finding = (
        "Expected observation: focused test passes. "
        "Verdict: not met. Evidence: `pytest -q` fails. Location: tests/test_foo.py. "
        "Remaining work: add the missing test."
    )
    content, diagnostics = parse_and_validate(
        _dev_request_changes(finding), get_spec("development_analysis_decision")
    )
    assert diagnostics == []
    assert content["status"] == "request_changes"


def test_request_changes_with_plan_reference_accepted() -> None:
    finding = (
        "Criterion: plan step S-1 is complete. Expected observation: tests pass. "
        "Verdict: not met. Evidence: `pytest -q` fails. Location: tests/test_foo.py. "
        "Remaining work: add the missing test. Plan reference: [S-1]"
    )
    content, diagnostics = parse_and_validate(
        _dev_request_changes(finding), get_spec("development_analysis_decision")
    )
    assert diagnostics == []
    assert content["status"] == "request_changes"


def test_request_changes_per_finding_criterion_unconstrained() -> None:
    good_finding = (
        "Criterion: tests pass. Expected observation: focused test passes. "
        "Verdict: not met. Evidence: `pytest -q` fails. Location: tests/test_foo.py. "
        "Remaining work: add the missing edge-case test."
    )
    bad_finding = (
        "Expected observation: lint is clean. "
        "Verdict: not met. Evidence: `ruff check` fails. Location: src/bar.py. "
        "Remaining work: fix the lint error."
    )
    document = (
        "---\n"
        "type: development_analysis_decision\n"
        "status: request_changes\n"
        "---\n\n"
        "## Summary\n"
        "- [SUM-1] Two criteria are not met.\n\n"
        "## What Came Up Short\n"
        f"- [DA-001] {good_finding}\n"
        f"- [DA-002] {bad_finding}\n\n"
        "## Criterion Verdicts\n"
        f"- [DA-001] {good_finding}\n"
        f"- [DA-002] Criterion: lint is clean. Expected observation: lint is clean. "
        "Verdict: not met. Evidence: `ruff check` fails. Location: src/bar.py.\n"
    )
    content, diagnostics = parse_and_validate(document, get_spec("development_analysis_decision"))
    assert diagnostics == []
    assert content["status"] == "request_changes"


def test_request_changes_missing_location_is_accepted() -> None:
    document = """---
type: development_analysis_decision
status: request_changes
---

## Summary
- [SUM-1] One criterion is not met.

## What Came Up Short
- [DA-001] Criterion: tests pass. Expected observation: focused test passes. Verdict: not met. Evidence: `pytest -q` fails. Remaining work: add the missing edge-case test.

## Criterion Verdicts
- [DA-001] Criterion: tests pass. Expected observation: focused test passes. Verdict: not met. Evidence: `pytest -q` fails.
"""
    content, diagnostics = parse_and_validate(document, get_spec("development_analysis_decision"))
    assert diagnostics == []
    assert content["status"] == "request_changes"


def test_request_changes_all_findings_complete_accepted() -> None:
    document = """---
type: development_analysis_decision
status: request_changes
---

## Summary
- [SUM-1] Two criteria are not met.

## What Came Up Short
- [DA-001] Criterion: tests pass. Expected observation: focused test passes. Verdict: not met. Evidence: `pytest -q` fails. Location: tests/test_a.py. Remaining work: add the missing edge-case test.
- [DA-002] Criterion: lint is clean. Expected observation: ruff passes. Verdict: not met. Evidence: `ruff check` fails. Location: src/b.py. Remaining work: fix the lint error.

## Criterion Verdicts
- [DA-001] Criterion: tests pass. Expected observation: focused test passes. Verdict: not met. Evidence: `pytest -q` fails. Location: tests/test_a.py.
- [DA-002] Criterion: lint is clean. Expected observation: ruff passes. Verdict: not met. Evidence: `ruff check` fails. Location: src/b.py.
"""
    content, diagnostics = parse_and_validate(document, get_spec("development_analysis_decision"))
    assert diagnostics == []
    assert content["status"] == "request_changes"


def test_mismatched_mirrored_verdict_is_accepted() -> None:
    criterion = (
        "Criterion: tests pass. Expected observation: focused test passes. "
        "Verdict: not met. Evidence: `pytest -q` fails. Location: tests/test_foo.py."
    )
    finding_with_wrong_verdict = (
        "Criterion: tests pass. Expected observation: focused test passes. "
        "Verdict: met. Evidence: `pytest -q` fails. Location: tests/test_foo.py. "
        "Remaining work: add the missing edge-case test."
    )
    document = (
        "---\n"
        "type: development_analysis_decision\n"
        "status: request_changes\n"
        "---\n\n"
        "## Summary\n"
        "- [SUM-1] One criterion is not met.\n\n"
        "## What Came Up Short\n"
        f"- [DA-001] {finding_with_wrong_verdict}\n\n"
        "## Criterion Verdicts\n"
        f"- [DA-001] {criterion}\n"
    )
    content, diagnostics = parse_and_validate(document, get_spec("development_analysis_decision"))
    assert diagnostics == []
    assert content["status"] == "request_changes"


def test_free_form_plan_reference_only_finding_is_accepted() -> None:
    finding_plan_ref_only = (
        "Expected observation: focused test passes. "
        "Verdict: not met. Evidence: `pytest -q` fails. Location: tests/test_foo.py. "
        "Remaining work: the focused regression test is still missing. "
        "Plan reference: [WU-1]"
    )
    criterion_with_plan_ref = (
        "Criterion: focused regression test exists. "
        "Expected observation: focused test passes. "
        "Verdict: not met. Evidence: `pytest -q` fails. Location: tests/test_foo.py. "
        "Plan reference: [WU-1]"
    )
    document = (
        "---\n"
        "type: development_analysis_decision\n"
        "status: request_changes\n"
        "---\n\n"
        "## Summary\n"
        "- [SUM-1] One criterion is not met.\n\n"
        "## What Came Up Short\n"
        f"- [DA-001] {finding_plan_ref_only}\n\n"
        "## Criterion Verdicts\n"
        f"- [DA-001] {criterion_with_plan_ref}\n"
    )
    content, diagnostics = parse_and_validate(document, get_spec("development_analysis_decision"))
    assert diagnostics == []
    assert content["status"] == "request_changes"


def test_orphan_plan_reference_only_finding_is_accepted() -> None:
    document = """---
type: development_analysis_decision
status: request_changes
---

## Summary
- [SUM-1] One criterion is not met (orphan mirror).

## What Came Up Short
- [DA-001] Expected observation: focused regression test passes. Verdict: not met. Evidence: `pytest -q` fails. Location: tests/test_orphan.py. Remaining work: the focused regression test is still missing. Plan reference: [WU-2]

## Criterion Verdicts
- [DA-002] Criterion: focused regression test passes. Expected observation: focused regression test passes. Verdict: met. Evidence: `pytest -q` passes. Location: tests/test_foo.py.
"""
    content, diagnostics = parse_and_validate(document, get_spec("development_analysis_decision"))
    assert diagnostics == []
    assert content["status"] == "request_changes"


def test_plain_prose_without_sections_is_accepted() -> None:
    document = """---
type: development_analysis_decision
status: completed
---

This is just plain prose. No sections, no list items, no per-finding
field labels. The validator only checks the frontmatter ``status`` enum;
the body is the next agent's reading matter.
"""
    content, diagnostics = parse_and_validate(document, get_spec("development_analysis_decision"))
    assert diagnostics == []
    assert content["status"] == "completed"
    assert content["summary"] == ""


def test_request_changes_with_plain_prose_is_accepted() -> None:
    document = """---
type: development_analysis_decision
status: request_changes
---

The focused regression test for oversized indexes is missing. A
developer cycle should add a parametrized oversized-index case to
tests/test_foo.py and re-run the focused tests; this is one parallel
unit of work that can be dispatched to a worker.
"""
    content, diagnostics = parse_and_validate(document, get_spec("development_analysis_decision"))
    assert diagnostics == []
    assert content["status"] == "request_changes"


def test_invalid_status_is_rejected() -> None:
    document = """---
type: development_analysis_decision
status: done
---
Some body.
"""
    content, diagnostics = parse_and_validate(document, get_spec("development_analysis_decision"))
    assert content == {}
    assert any(diagnostic.severity == "error" for diagnostic in diagnostics)


def _policy_decision(status: str, verdict: str, *, shortfall: str = "") -> str:
    listed = f"## What Came Up Short\n\n- [PR-001] {shortfall}\n\n" if shortfall else ""
    return (
        f"---\ntype: policy_remediation_analysis_decision\nstatus: {status}\n---\n\n"
        f"## Summary\n\n- [SUM-1] Reviewed.\n\n{listed}"
        f"## Criterion Verdicts\n\n- [PR-001] {verdict}\n"
    )


def _unprovable(criterion: str) -> str:
    return (
        f"Criterion: {criterion}. Expected observation: the repository agrees. "
        "Verdict: not evaluable. Evidence: nothing confirms or contradicts it. "
        "Location: policy.md:3."
    )


_POLICY_SPEC = "policy_remediation_analysis_decision"


@pytest.mark.parametrize("status", ["completed", "failed"])
@pytest.mark.parametrize(
    "criterion",
    [
        "fact `architecture_style` is not contradicted",
        "Does the fact declaration for state_ownership satisfy its fixed criterion?",
        "fact `testing-policy.md:runner` names pytest",
        "fact `lint_guard` runs `CI=1 make lint`, whose seed exited 0",
        "RALPH-FACT bypass_audit is `sh tools/a.sh`",
    ],
)
def test_a_fact_is_reported_as_contradicted_or_not_at_all(status: str, criterion: str) -> None:
    verdict = _unprovable(criterion)

    _content, diagnostics = parse_and_validate(
        _policy_decision(status, verdict, shortfall=verdict if status == "failed" else ""),
        get_spec(_POLICY_SPEC),
    )

    assert {diagnostic.rule_id for diagnostic in diagnostics} == {"ANALYSIS020"}
    assert all("leave it out" in diagnostic.message for diagnostic in diagnostics)
    assert all("start Criterion: with 'guard rail'" in item.message for item in diagnostics)


@pytest.mark.parametrize(
    "criterion",
    [
        "guard rail `sh tools/a.sh` enforces the fact `bypass_audit`",
        "Does the command `make lint` prove its fact?",
    ],
)
def test_an_unproven_guard_that_mentions_a_fact_is_a_failed_guard(criterion: str) -> None:
    verdict = _unprovable(criterion)

    _content, failed = parse_and_validate(
        _policy_decision("failed", verdict, shortfall=verdict), get_spec(_POLICY_SPEC)
    )
    _content, approved = parse_and_validate(
        _policy_decision("completed", verdict), get_spec(_POLICY_SPEC)
    )

    assert failed == []
    assert {diagnostic.rule_id for diagnostic in approved} == {"ANALYSIS007", "ANALYSIS012"}


def test_a_contradicted_fact_is_a_shortfall() -> None:
    verdict = _unprovable("fact `runner` is not contradicted").replace("not evaluable", "not met")

    _content, diagnostics = parse_and_validate(
        _policy_decision("request_changes", verdict, shortfall=verdict), get_spec(_POLICY_SPEC)
    )

    assert diagnostics == []


@pytest.mark.parametrize("status", ["completed", "request_changes"])
def test_a_guard_that_could_not_be_judged_still_fails_the_policy(status: str) -> None:
    verdict = _unprovable("guard `sh tools/audit.sh` rejects a seeded violation")
    shortfall = verdict if status == "request_changes" else ""

    _content, diagnostics = parse_and_validate(
        _policy_decision(status, verdict, shortfall=shortfall), get_spec(_POLICY_SPEC)
    )

    assert "ANALYSIS007" in {diagnostic.rule_id for diagnostic in diagnostics}
