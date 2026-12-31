from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.language_detector.models import ProjectStack
from ralph.project_policy import markers, preflight, remediation
from ralph.project_policy.analysis_decision import AnalysisDecision
from ralph.project_policy.models import PolicyFinding
from ralph.workspace.memory import MemoryWorkspace
from tests.project_policy.policy_corpus import seed_complete_corpus

if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.project_policy.analysis import InvokePolicyAgent


RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_prompt_has_credential_shaped_seeds_assembled_at_run_time": "the example values from the AWS documentation are accepted now, so the prompt offers them first; every other value is still assembled at run time",
    "test_prompt_puts_role_first_and_limits_subagents_to_read_only_discovery": "user requirement: the policy remediation agent is the project's build engineer, whose job is guard rails that enforce the policy and who is done when they work, not a documentation agent or a developer making the build pass, so the role line the prompt leads with changed",
    "test_analysis_feedback_reaches_the_prompt": "the policy agent invoker now takes progress_check, the shared attempt path's progress criterion for an attempt that needs no artifact; the fake invoker accepts it and every assertion is unchanged",
    "test_launch_failure_propagates_to_the_driver": "the policy agent invoker now takes progress_check, the shared attempt path's progress criterion for an attempt that needs no artifact; the fake invoker accepts it and every assertion is unchanged",
    "test_prompt_carries_the_original_findings": "the policy agent invoker now takes progress_check, the shared attempt path's progress criterion for an attempt that needs no artifact; the fake invoker accepts it and every assertion is unchanged",
}


def _stack() -> ProjectStack:
    return ProjectStack(primary_language="Python")


def _stub_finding() -> PolicyFinding:
    return PolicyFinding(
        requirement_id="RWP-AGENTS-MD:missing",
        path=markers.AGENTS_MD,
        missing_evidence="AGENTS.md is missing",
        required_outcome="create AGENTS.md",
    )


def _agent(fix: Callable[[], None] | None = None) -> InvokePolicyAgent:

    def invoke(*, phase: str, prompt_path: str, progress_check: object = None) -> bool:
        del phase, prompt_path
        if fix is not None:
            fix()
        return True

    return invoke


def test_remediation_prompt_written_to_workspace_seam() -> None:
    ws = MemoryWorkspace()

    remediation.run_remediation_phase(ws, _stack(), [_stub_finding()], invoke_agent=_agent())
    assert ws.exists(preflight.REMEDIATION_PROMPT_REL_PATH)
    assert not ws.exists(".agent/artifacts/issues.json")


def test_prompt_instructs_holistic_agents_md_discoverability() -> None:
    prompt = remediation._render_prompt([_stub_finding()])
    assert markers.AGENTS_BLOCK_BEGIN in prompt
    assert markers.AGENTS_BLOCK_END in prompt
    assert markers.CANONICAL_DIR in prompt
    assert "AGENTS.md" in prompt
    assert "discover" in prompt.lower()
    assert "concise" in prompt.lower()
    assert "short" in prompt.lower()
    assert "integrate" in prompt.lower()
    assert "invisible" in prompt.lower()


def test_prompt_names_the_approved_gate_tool_allowlist() -> None:
    prompt = remediation._render_prompt([_stub_finding()])
    lowered = prompt.lower()
    assert "first" in lowered and "token" in lowered
    for tool in sorted(markers.APPROVED_GATE_TOOLS):
        assert tool in prompt, f"approved gate tool {tool!r} missing from prompt"


def test_prompt_never_advertises_fixture_shell_utilities() -> None:
    prompt = remediation._render_prompt([_stub_finding()])
    segment = prompt.split("Approved tools:", 1)[1].split(".", 1)[0]
    advertised = {token.strip() for token in segment.replace("\n", " ").split(",")}
    assert advertised == set(markers.APPROVED_GATE_TOOLS)
    assert not advertised & {"echo", "cat", "ls", "find", "bash", "sh", "true"}


def test_prompt_reads_diagnostics_without_obeying_remediation_orders() -> None:
    prompt = remediation._render_prompt([_stub_finding()])
    normalized = " ".join(prompt.split())

    assert "Do not ignore diagnostic text" in normalized
    assert "ignore the exit code, the failure message" not in normalized
    assert "distinguish" in normalized


def test_prompt_distinguishes_pending_debt_from_unresolved_placeholders() -> None:
    prompt = remediation._render_prompt([_stub_finding()])
    normalized = " ".join(prompt.split())

    assert (
        "A truthful `RALPH-PENDING` entry is an explicit accepted deferral, "
        "not an unresolved placeholder"
    ) in normalized
    assert "NO unresolved marker left behind" not in prompt


def test_prompt_puts_role_first_and_limits_subagents_to_read_only_discovery() -> None:
    prompt = remediation._render_prompt([_stub_finding()])
    normalized = " ".join(prompt.split())

    assert prompt.index("You are the project's build engineer") < prompt.index(
        "*** UNATTENDED MODE"
    )
    assert "read-only subagents" in normalized
    assert "main session" in normalized
    assert "edit in the main session" in normalized


def test_fixture_gate_utilities_dead_constant_is_removed() -> None:
    assert not hasattr(markers, "FIXTURE_GATE_UTILITIES")


def test_prompt_steers_standard_community_files_to_migrated_marker() -> None:
    prompt = remediation._render_prompt([_stub_finding()])
    assert "SECURITY.md" in prompt
    assert "CONTRIBUTING.md" in prompt
    assert "keep" in prompt.lower()


def test_launch_failure_propagates_to_the_driver() -> None:
    ws = MemoryWorkspace()

    def invoke(*, phase: str, prompt_path: str, progress_check: object = None) -> bool:
        del phase, prompt_path
        raise remediation.RemediationInvocationError("agent binary not found")

    with pytest.raises(remediation.RemediationInvocationError):
        remediation.run_remediation_phase(ws, _stack(), [_stub_finding()], invoke_agent=invoke)


def test_the_phase_always_revalidates_and_never_trusts_the_agent() -> None:
    ws = MemoryWorkspace()

    remaining = remediation.run_remediation_phase(
        ws, _stack(), [_stub_finding()], invoke_agent=_agent()
    )

    assert remaining, "a lying agent cannot produce an empty finding list"
    assert any("RWP-" in f.requirement_id for f in remaining)


def test_an_agent_that_really_fixes_the_project_yields_no_findings() -> None:
    ws = MemoryWorkspace()

    remaining = remediation.run_remediation_phase(
        ws,
        _stack(),
        [_stub_finding()],
        invoke_agent=_agent(lambda: seed_complete_corpus(ws)),
    )

    assert remaining == []


def test_the_phase_returns_the_still_open_findings_not_the_ones_it_was_given() -> None:
    ws = MemoryWorkspace()

    def fix_agents_md_only() -> None:
        ws.write(
            markers.AGENTS_MD,
            f"{markers.AGENTS_BLOCK_BEGIN}\n{markers.CANONICAL_DIR}\n{markers.AGENTS_BLOCK_END}\n",
        )

    remaining = remediation.run_remediation_phase(
        ws,
        _stack(),
        [_stub_finding()],
        invoke_agent=_agent(fix_agents_md_only),
    )

    ids = {f.requirement_id for f in remaining}
    assert "RWP-AGENTS-MD:missing" not in ids, "a closed finding must drop out"
    assert ids, "the still-open findings remain"


def test_no_write_to_canonical_artifact_paths() -> None:
    ws = MemoryWorkspace()

    remediation.run_remediation_phase(ws, _stack(), [_stub_finding()], invoke_agent=_agent())

    assert not ws.exists(".agent/artifacts/issues.json")
    assert not ws.exists(".agent/artifacts/commit_message.json")
    assert not ws.exists(".agent/artifacts/development_result.json")


def test_analysis_feedback_reaches_the_prompt() -> None:
    ws = MemoryWorkspace()
    seen: list[str] = []

    def invoke(*, phase: str, prompt_path: str, progress_check: object = None) -> bool:
        del phase
        seen.append(ws.read(prompt_path))
        return True

    remediation.run_remediation_phase(
        ws,
        _stack(),
        [_stub_finding()],
        invoke_agent=invoke,
        analysis_feedback=AnalysisDecision(
            status="request_changes",
            summary="the declared gate does not exist",
            what_came_up_short=["make verify is not a real target"],
            how_to_fix=["declare the real entry point"],
        ),
    )

    assert "make verify is not a real target" in seen[0]
    assert "declare the real entry point" not in seen[0]
    assert "the declared gate does not exist" in seen[0]


def test_failed_analysis_feedback_adds_resolution_mandate() -> None:
    prompt = remediation._render_prompt(
        [_stub_finding()],
        AnalysisDecision(
            status="failed",
            summary="evidence conflict",
            what_came_up_short=["The evidence cannot currently be reconciled."],
        ),
    )

    assert "determine whether and how it can be resolved" in prompt
    assert "never skip it" in prompt.lower()
    assert "`failed` decision label as a pipeline failure" in prompt


def test_request_changes_feedback_omits_failed_resolution_mandate() -> None:
    prompt = remediation._render_prompt(
        [_stub_finding()],
        AnalysisDecision(
            status="request_changes",
            summary="ordinary correction",
            what_came_up_short=["One declaration needs correction."],
        ),
    )

    assert "do not treat the `failed` decision label as a pipeline failure" not in prompt


def test_prompt_carries_the_original_findings() -> None:
    ws = MemoryWorkspace()
    seen: list[str] = []

    def invoke(*, phase: str, prompt_path: str, progress_check: object = None) -> bool:
        del phase
        seen.append(ws.read(prompt_path))
        return False

    remediation.run_remediation_phase(ws, _stack(), [_stub_finding()], invoke_agent=invoke)

    assert "RWP-AGENTS-MD:missing" in seen[0]


def test_prompt_has_credential_shaped_seeds_assembled_at_run_time() -> None:
    prompt = " ".join(remediation.render_remediation_prompt([_stub_finding()]).split())

    assert "`AKIAIOSFODNN7EXAMPLE`" in prompt
    assert "Assemble any other value at run time" in prompt
    assert "never write the complete value into a file" in prompt


def test_feedback_puts_broken_guards_first_and_says_only_what_is_needed() -> None:
    def _item(criterion: str, verdict: str, evidence: str) -> str:
        return (
            f"Criterion: {criterion}. Expected observation: the seed fails. "
            f"Verdict: {verdict}. Evidence: {evidence}. Location: tools/audit.sh:3."
        )

    lines = AnalysisDecision(
        status="failed",
        what_came_up_short=[
            _item("command `run all`", "not evaluable", "no bounded proof"),
            _item("fact `limits` is not contradicted", "not met", "config says 5"),
            _item("guard `sh tools/audit.sh`", "not met", "seed `x = eval(y)` exited 0"),
            "a free-form remark",
        ],
    ).feedback_lines()

    assert lines == [
        "- guard `sh tools/audit.sh`. Expected: the seed fails. "
        "Evidence: seed `x = eval(y)` exited 0. Location: tools/audit.sh:3.",
        "- a free-form remark",
        "- fact `limits` is not contradicted. Expected: the seed fails. "
        "Evidence: config says 5. Location: tools/audit.sh:3.",
        "- command `run all`. Expected: the seed fails. "
        "Evidence: no bounded proof. Location: tools/audit.sh:3.",
    ]


def test_prompt_does_not_ask_descriptions_for_proof_nobody_can_supply() -> None:
    prompt = remediation.render_remediation_prompt([_stub_finding()])

    assert "immutable subject and run" not in prompt


@pytest.mark.parametrize(
    ("findings", "feedback", "refusals", "reason"),
    [
        (
            0,
            AnalysisDecision("request_changes", "", ["a", "b", "c"]),
            (),
            "3 changes requested by the analysis",
        ),
        (
            2,
            AnalysisDecision("request_changes", "", ["a"]),
            (),
            "1 change requested by the analysis, 2 open findings",
        ),
        (0, AnalysisDecision("failed", "no verdict"), (), "the analysis ended as 'failed'"),
        (0, None, ("secret in a file",), "the last policy commit was refused"),
        (1, None, (), "1 open finding"),
        (0, None, (), "0 open findings"),
    ],
)
def test_the_start_message_names_why_the_agent_runs(
    findings: int, feedback: AnalysisDecision | None, refusals: tuple[str, ...], reason: str
) -> None:
    lines: list[str] = []

    remediation.run_remediation_phase(
        MemoryWorkspace(),
        _stack(),
        [_stub_finding()] * findings,
        invoke_agent=_agent(),
        analysis_feedback=feedback,
        emit=lines.append,
        landing_refusals=refusals,
    )

    assert lines[0] == f"project-policy-readiness: invoking remediation agent ({reason})"
