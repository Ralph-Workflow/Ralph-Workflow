from __future__ import annotations

from ralph.config.enums import AgentTransport
from ralph.mcp.tools.client_tool_names import (
    fill_tool_name_prefix,
    tool_name_prefix_for_transport,
)
from ralph.project_policy import analysis, markers
from ralph.workspace.memory import MemoryWorkspace

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_analysis_prompt_names_every_supported_transport_tool": (
        "the prompt no longer lists the names of every client; each client reads the tools "
        "under its own names, and the test checks that for every transport"
    ),
}


def _prompt() -> str:
    return analysis._render_prompt(MemoryWorkspace())


def test_analysis_prompt_starts_with_the_review_instruction() -> None:
    prompt = _prompt()

    first_nonempty = next(line for line in prompt.splitlines() if line.strip())

    assert (
        first_nonempty
        == "Judge the policy build system with fresh evidence and submit one decision artifact."
    )
    assert prompt.index(first_nonempty) < prompt.index("*** UNATTENDED MODE")


def test_analysis_prompt_names_every_supported_transport_tool() -> None:
    prompt = _prompt()

    for transport in AgentTransport:
        prefix = tool_name_prefix_for_transport(transport)
        read = fill_tool_name_prefix(prompt, prefix)
        for tool_name in (
            "ralph_submit_md_artifact",
            "ralph_verify_md_artifact",
            "declare_complete",
        ):
            assert f"`{prefix}{tool_name}`" in read


def test_analysis_prompt_accepts_truthful_pending_markers() -> None:
    prompt = _prompt()

    assert "truthful deferral instead of probing its deferred gate" in prompt
    assert "A truthful `RALPH-PENDING` marker is compatible with `completed`" in prompt
    assert "resolved `RALPH-FACT:`" in prompt


def test_analysis_prompt_names_the_approved_pending_gate_tools() -> None:
    normalized = " ".join(_prompt().split())
    approved_segment = normalized.split("approved first tokens:", 1)[1].split(")", 1)[0]
    advertised = {name.strip() for name in approved_segment.split(",")}

    assert advertised == set(markers.APPROVED_GATE_TOOLS)


def test_analysis_prompt_requires_truthful_failure_attribution() -> None:
    prompt = _prompt()
    normalized = " ".join(prompt.split())

    assert "Record the attribution; do not request changes" in normalized
    assert "IGNORE IT" not in prompt
    assert "Whatever exit code it returns is fine" not in prompt


def test_analysis_prompt_uses_subagents_for_independent_evidence() -> None:
    prompt = _prompt()

    assert "subagent" in prompt.lower()
    assert "concurrent read-only subagents" in prompt.lower()
    assert "main session" in prompt.lower()


def test_analysis_prompt_teaches_evidence_only_decision_invariants() -> None:
    normalized = " ".join(_prompt().split())

    assert "Include the evidence-citing summary and `## Criterion Verdicts`" in normalized
    assert "mirror each attributable localized non-met verdict" in normalized
    assert "do not propose remedies" in normalized


def test_analysis_prompt_keeps_declare_complete_as_the_final_action() -> None:
    prompt = _prompt()
    declaration_index = prompt.rindex("After a valid receipt")

    assert declaration_index > prompt.rindex("## Criterion Verdicts")
    assert "as your final explicit action" in prompt[declaration_index:]
    assert prompt[declaration_index:].rstrip().endswith("final explicit action.")


def test_analysis_prompt_judges_a_full_gate_without_ever_running_it() -> None:
    prompt = " ".join(_prompt().split())

    assert "the full gate before completion" not in prompt
    for field in ("wiring", "guard", "probe", "seed_exit_code", "clean_exit_code"):
        assert f'"{field}"' in prompt
    assert '"product_violation"' in prompt
    assert '"missing_dependency"' in prompt
    assert "is `met` when its wiring runs the guard rails" in prompt


def test_analysis_prompt_judges_a_description_only_by_contradiction() -> None:
    prompt = " ".join(_prompt().split())

    assert "the repository contradicts it" in prompt
    assert "name its key in the summary and leave it out of the verdicts" in prompt
    for unattainable in (
        "immutable subject and run",
        "independent verdict",
        "For every declared fact",
    ):
        assert unattainable not in prompt


def test_analysis_prompt_asks_for_one_short_item_per_defect_guards_first() -> None:
    prompt = " ".join(_prompt().split())

    assert "one verdict per enforcing command" in prompt
    assert "a seed for each rule they promise fails" in prompt
    assert "One defect is one item" in prompt
    assert "The full gate and the whole suite are exempt" in prompt
    assert "at most 80 words" in prompt
    assert "guard rails that let a seed through come first" in prompt
    assert "the seed that escaped" in prompt
