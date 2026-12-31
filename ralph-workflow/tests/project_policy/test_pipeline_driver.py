from __future__ import annotations

import pytest

from ralph.project_policy import analysis, pipeline_driver, remediation
from ralph.project_policy.models import PolicyFinding, ReadinessStatus
from ralph.project_policy.pipeline_graph import (
    DEFAULT_ANALYSIS_CAP,
    PHASE_ANALYSIS,
    PHASE_REMEDIATION,
)
from ralph.workspace.memory import MemoryWorkspace
from tests.project_policy.policy_corpus import recorded_points_caught, seed_complete_corpus, stack

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_launch_crash_in_the_analysis_phase_does_not_escape_the_driver": "the policy agent invoker now takes progress_check, the shared attempt path's progress criterion for an attempt that needs no artifact; the fake invoker accepts it and every assertion is unchanged",
    "test_request_changes_loops_back_and_carries_feedback_forward": "the policy agent invoker now takes progress_check, the shared attempt path's progress criterion for an attempt that needs no artifact; the fake invoker accepts it and every assertion is unchanged; a completed decision now closes an earlier point only by its state field, as the submission check requires; the simulated reviewer writes that item for each point recorded at that moment, and every assertion is unchanged",
    "test_noncompleted_analysis_routes_to_remediation": "a completed decision now closes an earlier point only by its state field, as the submission check requires; the simulated reviewer writes that item for each point recorded at that moment, and every assertion is unchanged",
    "test_run_agents_entry_routes_into_remediation_when_the_audit_fails": "a completed decision now closes an earlier point only by its state field, as the submission check requires; the simulated reviewer writes that item for each point recorded at that moment, and every assertion is unchanged",
    "test_on_remediation_attempt_callback_receives_live_attempt_numbers": "a completed decision now closes an earlier point only by its state field, as the submission check requires; the simulated reviewer writes that item for each point recorded at that moment, and every assertion is unchanged",
    "test_every_remediation_round_is_landed_when_it_ends": "a completed decision now closes an earlier point only by its state field, as the submission check requires; the simulated reviewer writes that item for each point recorded at that moment, and every assertion is unchanged",
}


def _finding() -> PolicyFinding:
    return PolicyFinding(
        requirement_id="RWP-CORE:testing-policy.md",
        path="docs/ralph-workflow-policy/testing-policy.md",
        missing_evidence="file does not exist",
        required_outcome="create it",
    )


def _submit_decision(
    workspace: MemoryWorkspace,
    status: str,
    *,
    what_came_up_short: list[str] | None = None,
) -> None:
    workspace.mkdirs(".agent/artifacts")
    shortcomings = what_came_up_short or []
    if status in {"request_changes", "failed"} and not shortcomings:
        shortcomings = ["The policy review found a concrete gap."]
    extra_sections = ""
    verdict = "not met" if shortcomings else "met"
    verdict_evidence = shortcomings[0] if shortcomings else "declared policy probes were inspected"
    if shortcomings:
        short_items = "\n".join(
            f"- [PR-{index:03d}] Criterion: declared policy fact holds. Expected observation: "
            f"the declared probe resolves. Verdict: not met. Evidence: {item}. "
            "Location: policy declaration."
            for index, item in enumerate(shortcomings, start=1)
        )
        extra_sections = f"\n## What Came Up Short\n\n{short_items}\n"
    if status == "completed":
        extra_sections += recorded_points_caught(workspace)
    workspace.write(
        analysis.ANALYSIS_ARTIFACT_REL_PATH,
        (
            "---\n"
            f"type: {analysis.ANALYSIS_ARTIFACT_TYPE}\n"
            f"status: {status}\n"
            "---\n\n"
            "## Summary\n\n"
            "- [SUM-1] Review complete. Evidence: declared policy probes were inspected.\n"
            f"{extra_sections}"
            "\n## Criterion Verdicts\n\n"
            f"- [PR-001] Criterion: declared policy fact holds. Expected observation: the declared probe resolves. Verdict: {verdict}. Evidence: {verdict_evidence}. Location: policy declaration.\n"
        ),
    )


class _Recorder:
    def __init__(
        self,
        workspace: MemoryWorkspace,
        *,
        decisions: list[str],
        fix_on_call: int | None = 1,
    ) -> None:
        self.workspace = workspace
        self.decisions = list(decisions)
        self.fix_on_call = fix_on_call
        self.phases: list[str] = []
        self._remediation_calls = 0

    def __call__(self, *, phase: str, prompt_path: str, progress_check: object = None) -> bool:
        del prompt_path
        self.phases.append(phase)
        if phase == PHASE_REMEDIATION:
            self._remediation_calls += 1
            if self.fix_on_call is not None and self._remediation_calls == self.fix_on_call:
                seed_complete_corpus(self.workspace)
            return True
        decision = self.decisions.pop(0) if self.decisions else "request_changes"
        _submit_decision(self.workspace, decision)
        return True

    @property
    def trace(self) -> str:
        return " ".join("R" if phase == PHASE_REMEDIATION else "A" for phase in self.phases)


def test_happy_path_is_one_remediation_then_one_analysis() -> None:
    ws = MemoryWorkspace()
    agent = _Recorder(ws, decisions=["completed"])

    result = pipeline_driver.run_policy_pipeline(ws, stack(), [_finding()], invoke_agent=agent)

    assert agent.trace == "R A"
    assert result.status is ReadinessStatus.READY


def test_exhausted_analysis_ends_on_a_final_remediation() -> None:
    ws = MemoryWorkspace()
    agent = _Recorder(ws, decisions=["request_changes"] * 4)

    result = pipeline_driver.run_policy_pipeline(ws, stack(), [_finding()], invoke_agent=agent)

    assert agent.trace == "R A R A R A R"
    assert agent.phases.count(PHASE_ANALYSIS) == DEFAULT_ANALYSIS_CAP
    assert agent.phases[-1] == PHASE_REMEDIATION
    assert result.status is ReadinessStatus.BLOCKED


def test_analysis_is_never_consulted_while_the_validator_still_fails() -> None:
    ws = MemoryWorkspace()
    agent = _Recorder(ws, decisions=["completed"], fix_on_call=None)

    result = pipeline_driver.run_policy_pipeline(ws, stack(), [_finding()], invoke_agent=agent)

    assert PHASE_ANALYSIS not in agent.phases, agent.trace
    assert result.status is ReadinessStatus.BLOCKED
    assert result.findings, "the still-open findings must be preserved"


def test_a_forged_completed_cannot_produce_ready_while_findings_remain() -> None:
    ws = MemoryWorkspace()
    _submit_decision(ws, "completed")
    agent = _Recorder(ws, decisions=["completed"], fix_on_call=None)

    result = pipeline_driver.run_policy_pipeline(ws, stack(), [_finding()], invoke_agent=agent)

    assert result.status is ReadinessStatus.BLOCKED


def test_request_changes_loops_back_and_carries_feedback_forward() -> None:
    ws = MemoryWorkspace()
    prompts: list[str] = []

    def agent(*, phase: str, prompt_path: str, progress_check: object = None) -> bool:
        if phase == PHASE_REMEDIATION:
            seed_complete_corpus(ws)
            prompts.append(ws.read(prompt_path))
            return True
        status = "completed" if len(prompts) >= 2 else "request_changes"
        _submit_decision(
            ws,
            status,
            what_came_up_short=(
                None if status == "completed" else ["make verify does not resolve"]
            ),
        )
        return True

    result = pipeline_driver.run_policy_pipeline(ws, stack(), [_finding()], invoke_agent=agent)

    assert result.status is ReadinessStatus.READY
    assert len(prompts) == 2
    assert "make verify does not resolve" not in prompts[0]
    assert "Evidence: make verify does not resolve" in prompts[1], (
        "the second remediation prompt must carry the reviewer's finding"
    )


@pytest.mark.parametrize("status", ["request_changes", "failed"])
def test_noncompleted_analysis_routes_to_remediation(status: str) -> None:
    ws = MemoryWorkspace()
    seed_complete_corpus(ws)
    agent = _Recorder(ws, decisions=[status, "completed"])

    result = pipeline_driver.run_policy_pipeline(
        ws, stack(), [], invoke_agent=agent, entry_phase=PHASE_ANALYSIS
    )

    assert agent.trace == "A R A"
    assert result.status is ReadinessStatus.READY


def test_run_agents_entry_reviews_a_clean_policy_without_remediating() -> None:
    ws = MemoryWorkspace()
    seed_complete_corpus(ws)
    agent = _Recorder(ws, decisions=["completed"])

    result = pipeline_driver.run_policy_pipeline(
        ws, stack(), [], invoke_agent=agent, entry_phase=PHASE_ANALYSIS
    )

    assert agent.trace == "A"
    assert PHASE_REMEDIATION not in agent.phases, "nothing may be overwritten"
    assert result.status is ReadinessStatus.READY


def test_run_agents_entry_routes_into_remediation_when_the_audit_fails() -> None:
    ws = MemoryWorkspace()
    seed_complete_corpus(ws)
    agent = _Recorder(ws, decisions=["request_changes", "completed"])

    result = pipeline_driver.run_policy_pipeline(
        ws, stack(), [], invoke_agent=agent, entry_phase=PHASE_ANALYSIS
    )

    assert agent.trace == "A R A"
    assert result.status is ReadinessStatus.READY


@pytest.mark.parametrize("cap", [1, 2, 5])
def test_analysis_invocations_never_exceed_the_cap(cap: int) -> None:
    ws = MemoryWorkspace()
    agent = _Recorder(ws, decisions=["request_changes"] * (cap + 3))

    pipeline_driver.run_policy_pipeline(
        ws, stack(), [_finding()], invoke_agent=agent, analysis_cap=cap
    )

    assert agent.phases.count(PHASE_ANALYSIS) == cap
    assert agent.phases.count(PHASE_REMEDIATION) == cap + 1


def test_a_launch_crash_in_the_analysis_phase_does_not_escape_the_driver() -> None:
    ws = MemoryWorkspace()
    seed_complete_corpus(ws)

    def invoke(*, phase: str, prompt_path: str, progress_check: object = None) -> bool:
        del prompt_path
        if phase == PHASE_ANALYSIS:
            raise remediation.RemediationInvocationError("agent binary not found")
        return True

    result = pipeline_driver.run_policy_pipeline(
        ws, stack(), [], invoke_agent=invoke, entry_phase=PHASE_ANALYSIS
    )

    assert result.status is ReadinessStatus.BLOCKED
    assert any("could not be launched" in line for line in result.report_lines)


def test_an_analysis_entry_with_a_spent_budget_still_terminates() -> None:
    ws = MemoryWorkspace()
    seed_complete_corpus(ws)
    agent = _Recorder(ws, decisions=["completed"])

    result = pipeline_driver.run_policy_pipeline(
        ws,
        stack(),
        [],
        invoke_agent=agent,
        entry_phase=PHASE_ANALYSIS,
        analysis_cap=0,
    )

    assert agent.phases == [], "a spent budget must invoke no analysis agent at all"
    assert result.status is ReadinessStatus.BLOCKED


def test_on_remediation_attempt_callback_receives_live_attempt_numbers() -> None:
    ws = MemoryWorkspace()
    agent = _Recorder(ws, decisions=["request_changes", "completed"])

    seen_attempts: list[int] = []

    def _on_attempt(attempt: int) -> None:
        seen_attempts.append(attempt)

    result = pipeline_driver.run_policy_pipeline(
        ws,
        stack(),
        [_finding()],
        invoke_agent=agent,
        on_remediation_attempt=_on_attempt,
    )

    assert result.status is ReadinessStatus.READY
    remediation_count = agent.phases.count(PHASE_REMEDIATION)
    assert remediation_count >= 2, "the test fixture must drive at least two remediation attempts"
    assert len(seen_attempts) == remediation_count
    assert seen_attempts == list(range(1, remediation_count + 1))
    assert seen_attempts[0] == 1
    assert seen_attempts[1] == 2


def test_on_remediation_attempt_callback_defaults_to_noop() -> None:
    ws = MemoryWorkspace()
    agent = _Recorder(ws, decisions=["completed"])

    result = pipeline_driver.run_policy_pipeline(ws, stack(), [_finding()], invoke_agent=agent)

    assert result.status is ReadinessStatus.READY


def test_every_remediation_round_is_landed_when_it_ends() -> None:
    ws = MemoryWorkspace()
    agent = _Recorder(ws, decisions=["request_changes", "completed"])
    events: list[str] = []

    result = pipeline_driver.run_policy_pipeline(
        ws,
        stack(),
        [_finding()],
        invoke_agent=agent,
        on_remediation_attempt=lambda attempt: events.append(f"start {attempt}"),
        on_remediation_round_end=lambda attempt: events.append(f"land {attempt}"),
    )

    assert result.status is ReadinessStatus.READY
    rounds = agent.phases.count(PHASE_REMEDIATION)
    assert rounds >= 2
    assert events == [entry for n in range(1, rounds + 1) for entry in (f"start {n}", f"land {n}")]


def test_a_refused_round_tells_analysis_and_the_next_remediation_and_is_never_approved() -> None:
    ws = MemoryWorkspace()
    reason = "policy.md: Run every gate: deterministic enforcement replaced by advisory"
    prompts: list[tuple[str, str]] = []
    emitted: list[str] = []
    recorder = _Recorder(ws, decisions=["completed", "completed"])

    def invoke(*, phase: str, prompt_path: str, progress_check: object = None) -> bool:
        prompts.append((phase, ws.read(prompt_path)))
        return recorder(phase=phase, prompt_path=prompt_path, progress_check=progress_check)

    result = pipeline_driver.run_policy_pipeline(
        ws,
        stack(),
        [_finding()],
        invoke_agent=invoke,
        emit=emitted.append,
        on_remediation_round_end=lambda attempt: (reason,) if attempt == 1 else (),
    )

    assert recorder.trace == "R A R A"
    assert [reason in text for _phase, text in prompts] == [False, True, True, False]
    assert result.status is ReadinessStatus.READY
    assert any("NOT committed" in line and reason in line for line in emitted)


def test_a_run_that_ends_refused_is_not_ready_and_reports_the_reason() -> None:
    ws = MemoryWorkspace()

    result = pipeline_driver.run_policy_pipeline(
        ws,
        stack(),
        [_finding()],
        invoke_agent=_Recorder(ws, decisions=["completed"] * 4),
        on_remediation_round_end=lambda _attempt: ("tools/audit.sh: refused",),
    )

    assert result.status is ReadinessStatus.BLOCKED
    assert any("tools/audit.sh: refused" in line for line in result.report_lines)
