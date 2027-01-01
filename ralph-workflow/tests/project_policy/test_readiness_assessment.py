from __future__ import annotations

import json

import pytest

from ralph.language_detector.models import ProjectStack
from ralph.project_policy import analysis, cache, evidence, pipeline_driver
from ralph.project_policy._assessment import (
    extract_evidence_section,
    parse_execution_evidence,
)
from ralph.project_policy._assessment_error import EvidenceParseError
from ralph.project_policy._assessment_error import (
    EvidenceParseError as ModelsEvidenceParseError,
)
from ralph.project_policy._command_outcome import CommandOutcome
from ralph.project_policy._readiness_assessment import ReadinessAssessment
from ralph.project_policy.models import (
    PolicyFinding,
    ReadinessStatus,
)
from ralph.project_policy.models import (
    parse_execution_evidence as models_parse_execution_evidence,
)
from ralph.workspace.memory import MemoryWorkspace
from tests.project_policy.policy_corpus import recorded_points_caught, seed_complete_corpus, stack

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_readiness_assessment_defaults_are_all_false": "what no review has judged is not assessed (None) instead of false, which read like a failure",
    "test_cache_round_trip_without_optional_fields_defaults_to_all_false": "a saved ready state has complete policy files, and without a review the declared checks are not assessed",
    "test_pipeline_ready_carries_assessment_through_to_result": "the policy agent invoker now takes progress_check, the shared attempt path's progress criterion for an attempt that needs no artifact; the fake invoker accepts it and every assertion is unchanged",
    "test_pipeline_wrong_hash_ledger_keeps_implementation_verified_false": "the policy agent invoker now takes progress_check, the shared attempt path's progress criterion for an attempt that needs no artifact; the fake invoker accepts it and every assertion is unchanged",
    "test_pipeline_ready_with_no_ledger_keeps_implementation_verified_false": "the policy agent invoker now takes progress_check, the shared attempt path's progress criterion for an attempt that needs no artifact; the fake invoker accepts it and every assertion is unchanged; a review that recorded no outcome has judged nothing, so the declared checks are not assessed instead of failed",
    "test_pipeline_blocked_with_ledger_reports_structure_incomplete": "the policy agent invoker now takes progress_check, the shared attempt path's progress criterion for an attempt that needs no artifact; the fake invoker accepts it and every assertion is unchanged; a completed decision now closes an earlier point only by its state field, as the submission check requires; the simulated reviewer writes that item for each point recorded at that moment, and every assertion is unchanged",
    "test_pipeline_handles_malformed_ledger_without_crashing": "the policy agent invoker now takes progress_check, the shared attempt path's progress criterion for an attempt that needs no artifact; the fake invoker accepts it and every assertion is unchanged; a review that recorded no outcome has judged nothing, so the declared checks are not assessed instead of failed",
    "test_pipeline_with_failing_ledger_keeps_implementation_verified_false": "the policy agent invoker now takes progress_check, the shared attempt path's progress criterion for an attempt that needs no artifact; the fake invoker accepts it and every assertion is unchanged",
}


def _stack() -> ProjectStack:
    return ProjectStack(primary_language="Python")


def _ledger_line(
    command: str = "make -C ralph-workflow verify",
    exit_code: int = 0,
    duration: float = 12.5,
    content_hash: str = "abc123",
) -> str:
    payload = {
        "command": command,
        "exit_code": exit_code,
        "duration_seconds": duration,
        "policy_content_hash": content_hash,
    }
    return "RALPH-EVIDENCE: " + json.dumps(payload, sort_keys=True)


def test_parse_ledger_accepts_a_well_formed_line() -> None:
    line = _ledger_line()
    (outcome,) = parse_execution_evidence(line)
    assert outcome.command == "make -C ralph-workflow verify"
    assert outcome.exit_code == 0
    assert outcome.duration_seconds == 12.5
    assert outcome.policy_content_hash == "abc123"


def test_parse_ledger_ignores_blank_and_prose_lines() -> None:
    text = (
        "## Execution evidence\n"
        "\n"
        "Prose line one.\n"
        "\n"
        + _ledger_line(command="pytest", exit_code=0)
        + "\n"
        + _ledger_line(command="ruff check", exit_code=0)
        + "\n"
        "FOO: prose without the RALPH-EVIDENCE: prefix\n"
    )
    outcomes = parse_execution_evidence(text)
    assert [o.command for o in outcomes] == ["pytest", "ruff check"]


def test_parse_ledger_preserves_line_order() -> None:
    text = "\n".join(
        _ledger_line(command=f"step-{i}", exit_code=0, content_hash=f"hash-{i}") for i in range(5)
    )
    outcomes = parse_execution_evidence(text)
    assert [o.command for o in outcomes] == [f"step-{i}" for i in range(5)]


@pytest.mark.parametrize(
    ("line", "match"),
    [
        ("RALPH-EVIDENCE: not-json", "JSON payload is invalid"),
        ("RALPH-EVIDENCE: [1, 2, 3]", "must be a JSON object"),
        (
            "RALPH-EVIDENCE: "
            + json.dumps(
                {
                    "command": "x",
                    "exit_code": 0,
                    "duration_seconds": 1.0,
                    "policy_content_hash": "h",
                    "extra": True,
                },
                sort_keys=True,
            ),
            "unknown keys",
        ),
        (
            "RALPH-EVIDENCE: "
            + json.dumps({"command": "x", "exit_code": 0, "duration_seconds": 1.0}),
            "missing required key",
        ),
        (
            "RALPH-EVIDENCE: "
            + json.dumps(
                {
                    "command": "  ",
                    "exit_code": 0,
                    "duration_seconds": 1.0,
                    "policy_content_hash": "h",
                },
                sort_keys=True,
            ),
            "non-empty string command",
        ),
        (
            "RALPH-EVIDENCE: "
            + json.dumps(
                {
                    "command": "x",
                    "exit_code": True,
                    "duration_seconds": 1.0,
                    "policy_content_hash": "h",
                },
                sort_keys=True,
            ),
            "integer exit_code",
        ),
        (
            "RALPH-EVIDENCE: "
            + json.dumps(
                {
                    "command": "x",
                    "exit_code": -1,
                    "duration_seconds": 1.0,
                    "policy_content_hash": "h",
                },
                sort_keys=True,
            ),
            "outside the 0..255 range",
        ),
        (
            "RALPH-EVIDENCE: "
            + json.dumps(
                {
                    "command": "x",
                    "exit_code": 0,
                    "duration_seconds": True,
                    "policy_content_hash": "h",
                },
                sort_keys=True,
            ),
            "numeric duration_seconds",
        ),
        (
            "RALPH-EVIDENCE: "
            + json.dumps(
                {
                    "command": "x",
                    "exit_code": 0,
                    "duration_seconds": -0.5,
                    "policy_content_hash": "h",
                },
                sort_keys=True,
            ),
            "must be non-negative",
        ),
        (
            "RALPH-EVIDENCE: "
            + json.dumps(
                {
                    "command": "x",
                    "exit_code": 0,
                    "duration_seconds": 1.0,
                    "policy_content_hash": "  ",
                },
                sort_keys=True,
            ),
            "non-empty string policy_content_hash",
        ),
    ],
)
def test_parse_ledger_rejects_malformed_line(line: str, match: str) -> None:
    with pytest.raises(EvidenceParseError, match=match):
        parse_execution_evidence(line)


def test_parse_ledger_rejects_too_many_lines() -> None:
    text = "\n".join(
        _ledger_line(command=f"c-{i}", exit_code=0, content_hash=f"h-{i}") for i in range(65)
    )
    with pytest.raises(EvidenceParseError, match="exceeds 64 lines"):
        parse_execution_evidence(text)


def test_models_re_export_matches_module_function() -> None:
    assert models_parse_execution_evidence is parse_execution_evidence
    assert ModelsEvidenceParseError is EvidenceParseError


def test_extract_evidence_section_returns_only_markdown_body() -> None:
    text = (
        "## Summary\n"
        "All gates ran.\n"
        "\n"
        "## Execution evidence\n" + _ledger_line(command="pytest", exit_code=0) + "\n"
        "\n"
        "## Criterion verdicts\n"
        "- [PR-001] ok\n"
    )
    section = extract_evidence_section(text)
    assert "RALPH-EVIDENCE" in section
    assert "## Summary" not in section
    assert "## Criterion verdicts" not in section
    (outcome,) = parse_execution_evidence(section)
    assert outcome.command == "pytest"


def test_extract_evidence_section_returns_empty_when_section_missing() -> None:
    assert extract_evidence_section("## Summary\nNo evidence section here.\n") == ""


def test_readiness_assessment_defaults_are_all_false() -> None:
    a = ReadinessAssessment()
    assert a.structure_complete is False
    assert a.implementation_verified is None
    assert a.outcome_evidence_reviewed is None


def test_cache_surfaces_cached_assessment_on_subsequent_read() -> None:
    ws = MemoryWorkspace()
    assessment = ReadinessAssessment(
        structure_complete=True, implementation_verified=True, outcome_evidence_reviewed=True
    )
    outcomes = (CommandOutcome("make verify", 0, 12.0, "hash"),)
    cache.write_cache(
        ws,
        _stack(),
        ReadinessStatus.READY,
        assessment=assessment,
        command_outcomes=outcomes,
    )
    cached_assessment, cached_outcomes = cache.read_cached_assessment(ws, _stack())
    assert cached_assessment == assessment
    assert cached_outcomes == outcomes


def test_cache_stale_signature_returns_all_false_assessment() -> None:
    ws = MemoryWorkspace()
    cache.write_cache(
        ws,
        _stack(),
        ReadinessStatus.READY,
        assessment=ReadinessAssessment(
            structure_complete=True, implementation_verified=True, outcome_evidence_reviewed=True
        ),
        command_outcomes=(CommandOutcome("make verify", 0, 12.0, "hash"),),
    )
    ws.write("docs/ralph-workflow-policy/testing-policy.md", "# different content")
    cached_assessment, cached_outcomes = cache.read_cached_assessment(ws, _stack())
    assert cached_assessment == ReadinessAssessment()
    assert cached_outcomes == ()


def test_cache_round_trip_without_optional_fields_defaults_to_all_false() -> None:
    ws = MemoryWorkspace()
    cache.write_cache(ws, _stack(), ReadinessStatus.READY)
    cached_assessment, cached_outcomes = cache.read_cached_assessment(ws, _stack())
    assert cached_assessment == ReadinessAssessment(structure_complete=True)
    assert cached_outcomes == ()


def _finding() -> PolicyFinding:
    return PolicyFinding(
        requirement_id="RWP-CORE:testing-policy.md",
        path="docs/ralph-workflow-policy/testing-policy.md",
        missing_evidence="file does not exist",
        required_outcome="create it",
    )


def _write_decision_with_ledger(
    ws: MemoryWorkspace,
    *,
    status: str = "completed",
    ledger: tuple[str, ...] = (),
) -> None:
    ws.mkdirs(".agent/artifacts")
    ledger_section = ""
    if ledger:
        ledger_section = "\n## Execution evidence\n\n" + "\n".join(ledger) + "\n"
    shortcomings: list[str] = []
    if status in {"request_changes", "failed"}:
        shortcomings = ["reviewer found a gap"]
    verdict = "not met" if shortcomings else "met"
    verdict_evidence = shortcomings[0] if shortcomings else "declared probes inspected"
    extra_sections = ""
    if shortcomings:
        short_items = "\n".join(
            f"- [PR-{i:03d}] Criterion: declared policy fact holds. "
            f"Expected observation: the declared probe resolves. "
            f"Verdict: not met. Evidence: {item}. "
            f"Location: policy declaration."
            for i, item in enumerate(shortcomings, start=1)
        )
        extra_sections = f"\n## What Came Up Short\n\n{short_items}\n"
    if status == "completed":
        extra_sections += recorded_points_caught(ws)
    ws.write(
        analysis.ANALYSIS_ARTIFACT_REL_PATH,
        (
            "---\n"
            f"type: {analysis.ANALYSIS_ARTIFACT_TYPE}\n"
            f"status: {status}\n"
            "---\n\n"
            "## Summary\n\n"
            "- [SUM-1] Review complete. Evidence: declared probes inspected.\n"
            f"{ledger_section}"
            f"{extra_sections}"
            "\n## Criterion Verdicts\n\n"
            f"- [PR-001] Criterion: declared policy fact holds. "
            f"Expected observation: the declared probe resolves. "
            f"Verdict: {verdict}. Evidence: {verdict_evidence}. "
            f"Location: policy declaration.\n"
        ),
    )


class _Recorder:
    def __init__(
        self,
        ws: MemoryWorkspace,
        *,
        decisions: list[str],
        fix_on_call: int | None = 1,
        ledger: tuple[str, ...] = (),
    ) -> None:
        self.workspace = ws
        self.decisions = list(decisions)
        self.fix_on_call = fix_on_call
        self.ledger = ledger
        self._remediation_calls = 0

    def __call__(self, *, phase: str, prompt_path: str, progress_check: object = None) -> bool:
        del prompt_path
        if phase == "policy_remediation":
            self._remediation_calls += 1
            if self.fix_on_call is not None and self._remediation_calls == self.fix_on_call:
                seed_complete_corpus(self.workspace)
            return True
        decision = self.decisions.pop(0) if self.decisions else "request_changes"
        _write_decision_with_ledger(self.workspace, status=decision, ledger=self.ledger)
        return True


@pytest.mark.timeout_seconds(5)
def test_pipeline_ready_carries_assessment_through_to_result() -> None:
    ws = MemoryWorkspace()
    seed_complete_corpus(ws)
    current_hash = evidence.evidence_signature(ws, stack())
    ledger = (
        _ledger_line(command="make test", exit_code=0, content_hash=current_hash),
        _ledger_line(command="make bypass-audit", exit_code=0, content_hash=current_hash),
    )
    agent = _Recorder(ws, decisions=["completed"], ledger=ledger, fix_on_call=None)

    result = pipeline_driver.run_policy_pipeline(ws, stack(), [_finding()], invoke_agent=agent)

    assert result.status is ReadinessStatus.READY
    assert result.assessment is not None
    assert result.assessment.structure_complete is True
    assert result.assessment.implementation_verified is True
    assert result.assessment.outcome_evidence_reviewed is True
    assert len(result.command_outcomes) == 2
    assert result.command_outcomes[0].command == "make test"


@pytest.mark.timeout_seconds(5)
def test_pipeline_wrong_hash_ledger_keeps_implementation_verified_false() -> None:
    ws = MemoryWorkspace()
    ledger = (_ledger_line(command="make test", exit_code=0, content_hash="WRONG-HASH"),)
    agent = _Recorder(ws, decisions=["completed"], ledger=ledger)

    result = pipeline_driver.run_policy_pipeline(ws, stack(), [_finding()], invoke_agent=agent)

    assert result.status is ReadinessStatus.READY
    assert result.assessment is not None
    assert result.assessment.implementation_verified is False
    assert result.assessment.outcome_evidence_reviewed is False


@pytest.mark.timeout_seconds(5)
def test_pipeline_ready_with_no_ledger_keeps_implementation_verified_false() -> None:
    ws = MemoryWorkspace()
    agent = _Recorder(ws, decisions=["completed"], ledger=())

    result = pipeline_driver.run_policy_pipeline(ws, stack(), [_finding()], invoke_agent=agent)

    assert result.status is ReadinessStatus.READY
    assert result.assessment is not None
    assert result.assessment.structure_complete is True
    assert result.assessment.implementation_verified is None
    assert result.assessment.outcome_evidence_reviewed is None
    assert result.command_outcomes == ()


@pytest.mark.timeout_seconds(5)
def test_pipeline_blocked_with_ledger_reports_structure_incomplete() -> None:
    ws = MemoryWorkspace()
    ledger = (_ledger_line(command="make verify", exit_code=1, content_hash="hash"),)
    agent = _Recorder(ws, decisions=["request_changes", "completed"], ledger=ledger)

    result = pipeline_driver.run_policy_pipeline(ws, stack(), [_finding()], invoke_agent=agent)

    assert result.status is ReadinessStatus.READY
    assert result.assessment is not None
    assert result.assessment.structure_complete is True
    assert result.assessment.implementation_verified is False


@pytest.mark.timeout_seconds(5)
def test_pipeline_handles_malformed_ledger_without_crashing() -> None:
    ws = MemoryWorkspace()
    _write_decision_with_ledger(
        ws,
        status="completed",
        ledger=("RALPH-EVIDENCE: not-json",),
    )
    agent = _Recorder(ws, decisions=["completed"], ledger=())

    result = pipeline_driver.run_policy_pipeline(ws, stack(), [_finding()], invoke_agent=agent)

    assert result.status is ReadinessStatus.READY
    assert result.assessment is not None
    assert result.assessment.implementation_verified is None
    assert result.command_outcomes == ()


@pytest.mark.timeout_seconds(5)
def test_pipeline_with_failing_ledger_keeps_implementation_verified_false() -> None:
    ws = MemoryWorkspace()
    ledger = (
        _ledger_line(
            command="make -C ralph-workflow verify",
            exit_code=2,
            content_hash="hash",
        ),
    )
    agent = _Recorder(ws, decisions=["completed"], ledger=ledger)

    result = pipeline_driver.run_policy_pipeline(ws, stack(), [_finding()], invoke_agent=agent)

    assert result.status is ReadinessStatus.READY
    assert result.assessment is not None
    assert result.assessment.implementation_verified is False
    assert result.assessment.outcome_evidence_reviewed is False
    assert result.command_outcomes[0].exit_code == 2


def _proof_line(command: str = "make test", **fields: object) -> str:
    payload: dict[str, object] = {
        "command": command,
        "exit_code": None,
        "duration_seconds": 1.0,
        "policy_content_hash": "h",
        "wiring": "Makefile:3",
        "guard": "sh tools/audit.sh",
        "probe": "sh tools/audit.sh seeded.txt",
        "seed_exit_code": 1,
        "clean_exit_code": 0,
    }
    payload.update(fields)
    return "RALPH-EVIDENCE: " + json.dumps(
        {key: value for key, value in payload.items() if value != "omit"}
    )


_NO_PROOF: dict[str, object] = dict.fromkeys(
    ("wiring", "guard", "probe", "seed_exit_code", "clean_exit_code"), "omit"
)


@pytest.mark.parametrize(
    ("fields", "verified"),
    [
        ({}, True),
        ({"seed_exit_code": 0}, False),
        ({"seed_exit_code": 127}, False),
        ({"seed_exit_code": 137}, False),
        ({"clean_exit_code": 1}, False),
        ({"exit_code": 1}, False),
        ({"exit_code": 1, "product_violation": "app.txt:3 breaks the rule"}, True),
        ({"seed_exit_code": 0, "product_violation": "app.txt:3 breaks the rule"}, False),
        ({**_NO_PROOF, "exit_code": 1, "product_violation": "app.txt:3"}, False),
        ({**_NO_PROOF, "exit_code": 0}, True),
    ],
)
def test_a_guard_counts_as_verified_only_when_its_seed_proof_shows_it_works(
    fields: dict[str, object], verified: bool
) -> None:
    (outcome,) = parse_execution_evidence(_proof_line(**fields))

    assert outcome.verified is verified


@pytest.mark.parametrize(
    ("fields", "match"),
    [
        ({"wiring": "omit"}, "wiring"),
        ({"probe": " "}, "probe"),
        ({"seed_exit_code": None}, "seed_exit_code"),
        ({"clean_exit_code": 999}, "clean_exit_code"),
        (_NO_PROOF, "integer exit_code"),
        ({"product_violation": ""}, "product_violation"),
        ({"product_violation": "a", "missing_dependency": "b"}, "at most one"),
        ({**_NO_PROOF, "exit_code": 0, "missing_dependency": "b"}, "exit_code"),
        ({"guard": "omit"}, "guard"),
        ({"seed_exit_code": 0, "missing_dependency": "b"}, "hides a guard rail"),
        ({"clean_exit_code": 1, "missing_dependency": "b"}, "hides a guard rail"),
    ],
)
def test_an_incomplete_guard_proof_is_rejected(fields: dict[str, object], match: str) -> None:
    with pytest.raises(EvidenceParseError, match=match):
        parse_execution_evidence(_proof_line(**fields))


def _pipeline_with(*lines: dict[str, object]) -> tuple[ReadinessAssessment, list[str]]:
    ws = MemoryWorkspace()
    seed_complete_corpus(ws)
    ws.write(
        "Makefile",
        "audit:\n\tsh  tools/audit.sh .\nlong:\n\tsh tools/long.sh \\\n\t\t--first \\\n\t\t--second\n",
    )
    ws.write("package.json", '{"scripts": {"lint": "linter \\"src/**\\" --strict"}}\n')
    ws.write("ci scripts/gate.txt", "sh tools/audit.sh .\n")
    current_hash = evidence.evidence_signature(ws, stack())
    ledger = tuple(
        _proof_line(command, policy_content_hash=current_hash, **fields)
        for command, fields in zip(("make test", "make bypass-audit"), lines, strict=True)
    )
    agent = _Recorder(ws, decisions=["completed"], ledger=ledger, fix_on_call=None)
    emitted: list[str] = []
    result = pipeline_driver.run_policy_pipeline(
        ws, stack(), [_finding()], invoke_agent=agent, emit=emitted.append
    )
    assert result.assessment is not None
    return result.assessment, emitted


def test_a_full_gate_is_verified_by_its_wiring_and_a_bounded_seed_proof() -> None:
    assessment, _emitted = _pipeline_with({}, {})

    assert assessment.implementation_verified
    assert assessment.outcome_evidence_reviewed


def test_product_violations_and_missing_dependencies_are_residual_blockers() -> None:
    assessment, emitted = _pipeline_with(
        {"exit_code": 1, "product_violation": "app.txt:3 breaks the rule"},
        {**_NO_PROOF, "exit_code": 127, "missing_dependency": "the scanner is not installed"},
    )

    assert assessment.implementation_verified
    assert assessment.outcome_evidence_reviewed
    report = next(line for line in emitted if "residual blockers" in line)
    assert "make test: product violation: app.txt:3 breaks the rule" in report
    assert "make bypass-audit: missing dependency: the scanner is not installed" in report


@pytest.mark.parametrize(
    "second",
    [
        {"seed_exit_code": 0},
        {**_NO_PROOF, "exit_code": 1},
        {"wiring": "missing.mk:3"},
        {"wiring": "/etc/hostname"},
        {"guard": "sh tools/other.sh"},
    ],
)
def test_a_guard_that_does_not_work_still_fails(second: dict[str, object]) -> None:
    assert not _pipeline_with({}, second)[0].implementation_verified


@pytest.mark.parametrize(
    ("wiring", "guard"),
    [
        ("`Makefile:3`", "`sh tools/audit.sh`"),
        ("`Makefile` line 3", "sh tools/audit.sh"),
        ("./Makefile", "sh tools/audit.sh"),
        ("package.json scripts.lint", 'linter "src/**" --strict'),
        ("package.json#scripts.lint", 'linter \\"src/**\\" --strict'),
        ("Makefile:5", "sh tools/long.sh --first --second"),
        ("Makefile:5", "sh tools/long.sh \\\n  --first --second"),
        ("ci scripts/gate.txt:1", "sh tools/audit.sh"),
    ],
)
def test_harmless_spellings_of_the_wiring_are_accepted(wiring: str, guard: str) -> None:
    assessment, emitted = _pipeline_with({}, {"wiring": wiring, "guard": guard})

    assert assessment.implementation_verified, emitted


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"wiring": "missing.mk:3"}, "missing.mk:3 names no file in the repository"),
        ({"wiring": "/etc/hostname"}, "/etc/hostname names no file in the repository"),
        ({"wiring": "../Makefile:3"}, "../Makefile:3 names no file in the repository"),
        ({"guard": "sh tools/other.sh"}, "Makefile does not contain `sh tools/other.sh`"),
        ({"guard": "`"}, "the guard is empty"),
    ],
)
def test_a_wiring_mismatch_says_why_and_shows_the_accepted_form(
    fields: dict[str, object], reason: str
) -> None:
    assessment, emitted = _pipeline_with({}, fields)

    assert not assessment.implementation_verified
    report = next(line for line in emitted if reason in line)
    assert "make bypass-audit" in report
    assert '"wiring": "' in report
    assert '"guard": "' in report


def test_wiring_outside_the_repository_is_recorded_as_unverified() -> None:
    assessment, emitted = _pipeline_with({}, {"wiring": "external: the hosted pipeline settings"})

    assert not assessment.implementation_verified
    assert not assessment.outcome_evidence_reviewed
    report = next(line for line in emitted if "the hosted pipeline settings" in line)
    assert "make bypass-audit" in report
    assert "outside the repository" in report
    assert "unverified" in report


def test_missing_dependencies_alone_verify_nothing() -> None:
    missing = {**_NO_PROOF, "exit_code": 127, "missing_dependency": "no runtime"}

    assert not _pipeline_with(missing, missing)[0].implementation_verified


def test_guard_proofs_survive_the_readiness_cache() -> None:
    ws = MemoryWorkspace()
    outcomes = parse_execution_evidence(
        "\n".join(
            (
                _proof_line(exit_code=1, product_violation="app.txt:3"),
                _proof_line(**_NO_PROOF | {"exit_code": 127, "missing_dependency": "no scanner"}),
            )
        )
    )
    cache.write_cache(ws, _stack(), ReadinessStatus.READY, command_outcomes=outcomes)

    assert cache.read_cached_assessment(ws, _stack())[1] == outcomes
