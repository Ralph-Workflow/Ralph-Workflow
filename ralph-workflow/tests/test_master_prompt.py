from __future__ import annotations

from pathlib import Path

import pytest

import ralph.prompts.master_prompt as master_prompt_module
from ralph.config.enums import AgentTransport
from ralph.prompts.master_prompt import materialize_master_prompt


def test_materialize_master_prompt_creates_prompt_history_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        master_prompt_module,
        "_history_timestamp",
        lambda: "20260508T120000Z",
        raising=False,
    )
    (tmp_path / "PROMPT.md").write_text("new prompt", encoding="utf-8")

    materialize_master_prompt(
        workspace_root=tmp_path,
        name="planning",
        planning_style=True,
    )

    history_path = tmp_path / ".agent" / "prompt_history" / "PROMPT_20260508T120000Z.md"
    assert history_path.read_text(encoding="utf-8") == "new prompt"


def test_materialize_master_prompt_refreshes_product_criteria_from_prompt_md(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        master_prompt_module,
        "_history_timestamp",
        lambda: "20260508T120001Z",
        raising=False,
    )
    (tmp_path / ".agent").mkdir(parents=True, exist_ok=True)
    (tmp_path / "PROMPT.md").write_text("new prompt", encoding="utf-8")
    product_criteria_path = tmp_path / ".agent" / "PRODUCT_CRITERIA.md"
    product_criteria_path.write_text("old prompt", encoding="utf-8")

    master_prompt_path = materialize_master_prompt(
        workspace_root=tmp_path,
        name="planning",
        planning_style=True,
    )

    assert product_criteria_path.read_text(encoding="utf-8") == "new prompt"
    history_path = tmp_path / ".agent" / "prompt_history" / "PROMPT_20260508T120001Z.md"
    assert history_path.read_text(encoding="utf-8") == "new prompt"
    master_prompt = Path(master_prompt_path).read_text(encoding="utf-8")
    assert str(product_criteria_path) in master_prompt
    assert "source of truth for the current goal" in master_prompt


def test_materialize_master_prompt_includes_current_plan_handoff_when_present(
    tmp_path: Path,
) -> None:
    (tmp_path / ".agent").mkdir(parents=True, exist_ok=True)
    (tmp_path / "PROMPT.md").write_text("Implement the current plan", encoding="utf-8")
    plan_path = tmp_path / ".agent" / "PLAN.md"
    plan_path.write_text(
        "# Execution Plan\n\n1. Keep this pinned across compacts.\n",
        encoding="utf-8",
    )

    master_prompt_path = materialize_master_prompt(
        workspace_root=tmp_path,
        name="development",
    )

    master_prompt = Path(master_prompt_path).read_text(encoding="utf-8")
    assert str(plan_path) in master_prompt
    assert master_prompt.startswith("This is the session's master prompt")
    assert f"The durable copy of this master prompt is at:\n`{master_prompt_path}`" in master_prompt
    assert (
        f"after any context compaction, resume, or continuation, re-read "
        f"`{master_prompt_path}`" in master_prompt
    )
    assert "product criteria / task request is a DIFFERENT document" in master_prompt
    assert (
        "background product criteria only — do not let it override "
        "the plan or this master prompt" in master_prompt
    )
    assert (
        "The canonical plan is the source of truth for the current goal and execution steps"
        in master_prompt
    )


def test_materialize_master_prompt_ignores_plan_handoff_during_planning(
    tmp_path: Path,
) -> None:
    (tmp_path / ".agent").mkdir(parents=True, exist_ok=True)
    (tmp_path / "PROMPT.md").write_text("Plan the work", encoding="utf-8")
    plan_path = tmp_path / ".agent" / "PLAN.md"
    plan_path.write_text(
        "# Stale Plan\n\nDo not reuse this during planning.\n",
        encoding="utf-8",
    )

    master_prompt_path = materialize_master_prompt(
        workspace_root=tmp_path,
        name="planning",
        planning_style=True,
    )

    master_prompt = Path(master_prompt_path).read_text(encoding="utf-8")
    assert str(plan_path) not in master_prompt
    assert "source of truth for the current goal and execution steps" not in master_prompt
    assert "source of truth for the current goal" in master_prompt
    assert master_prompt.startswith("This is the session's master prompt")
    assert "task request (product criteria) is a DIFFERENT document" in master_prompt
    assert f"The durable copy of this master prompt is at:\n`{master_prompt_path}`" in master_prompt
    assert (
        f"after any context compaction, resume, or continuation, re-read "
        f"`{master_prompt_path}`" in master_prompt
    )


def test_materialize_master_prompt_uses_semantic_planning_style_for_custom_phase_name(
    tmp_path: Path,
) -> None:
    (tmp_path / ".agent").mkdir(parents=True, exist_ok=True)
    (tmp_path / "PROMPT.md").write_text("Design the work", encoding="utf-8")
    stale_plan = tmp_path / ".agent" / "PLAN.md"
    stale_plan.write_text("# Stale Plan\n\nDo not reuse.\n", encoding="utf-8")

    master_prompt_path = materialize_master_prompt(
        workspace_root=tmp_path,
        name="blueprint",
        planning_style=True,
    )

    master_prompt = Path(master_prompt_path).read_text(encoding="utf-8")
    assert str(stale_plan) not in master_prompt
    assert "task request (product criteria) is a DIFFERENT document" in master_prompt
    assert f"`{master_prompt_path}`" in master_prompt


def test_materialize_master_prompt_uses_worker_namespace_without_shared_singletons(
    tmp_path: Path,
) -> None:
    (tmp_path / "PROMPT.md").write_text("Worker-only prompt", encoding="utf-8")
    worker_namespace = tmp_path / ".agent" / "workers" / "unit-a"

    master_prompt_path = materialize_master_prompt(
        workspace_root=tmp_path,
        name="development",
        worker_namespace=worker_namespace,
    )

    worker_product_criteria = worker_namespace / "tmp" / "PRODUCT_CRITERIA.md"
    assert Path(master_prompt_path) == worker_namespace / "tmp" / "development_master_prompt.md"
    assert worker_product_criteria.read_text(encoding="utf-8") == "Worker-only prompt"
    assert not (tmp_path / ".agent" / "PRODUCT_CRITERIA.md").exists()
    assert not (tmp_path / ".agent" / "tmp" / "development_master_prompt.md").exists()


def test_materialize_master_prompt_in_worker_mode_does_not_write_shared_prompt_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        master_prompt_module,
        "_history_timestamp",
        lambda: "20260508T120002Z",
        raising=False,
    )
    (tmp_path / "PROMPT.md").write_text("Worker-only prompt", encoding="utf-8")
    worker_namespace = tmp_path / ".agent" / "workers" / "unit-a"

    materialize_master_prompt(
        workspace_root=tmp_path,
        name="development",
        worker_namespace=worker_namespace,
    )

    assert not (tmp_path / ".agent" / "prompt_history").exists()


def test_build_master_prompt_includes_dispatcher_hint_for_agy_transport() -> None:
    from ralph.prompts.master_prompt import build_master_prompt

    agy_prompt = build_master_prompt(
        planning_style=False,
        master_prompt_path="/tmp/agy_master.md",
        product_criteria_path="/tmp/PRODUCT_CRITERIA.md",
        current_plan_path=None,
        transport=AgentTransport.AGY,
    )
    assert "call_mcp_tool" in agy_prompt
    assert "ralph_submit_md_artifact" in agy_prompt
    assert "ralph" in agy_prompt


def test_build_master_prompt_does_not_include_dispatcher_hint_for_claude_transport() -> None:
    from ralph.prompts.master_prompt import build_master_prompt

    claude_prompt = build_master_prompt(
        planning_style=False,
        master_prompt_path="/tmp/claude_master.md",
        product_criteria_path="/tmp/PRODUCT_CRITERIA.md",
        current_plan_path=None,
        transport=AgentTransport.CLAUDE,
    )
    assert "call_mcp_tool" not in claude_prompt

    default_prompt = build_master_prompt(
        planning_style=False,
        master_prompt_path="/tmp/default_master.md",
        product_criteria_path="/tmp/PRODUCT_CRITERIA.md",
        current_plan_path=None,
    )
    assert "call_mcp_tool" not in default_prompt


@pytest.mark.parametrize("planning_style", [True, False])
@pytest.mark.parametrize("transport", [None, *AgentTransport])
def test_only_opencode_leads_are_told_what_an_empty_subagent_result_means(
    transport: AgentTransport | None, planning_style: bool
) -> None:
    prompt = master_prompt_module.build_master_prompt(
        planning_style=planning_style,
        master_prompt_path="/tmp/master.md",
        product_criteria_path="/tmp/PRODUCT_CRITERIA.md",
        transport=transport,
    )

    told = "An empty result from a subagent usually means that it was cut off" in prompt
    assert told is (transport is AgentTransport.OPENCODE)


def test_the_master_prompt_carries_no_template_syntax() -> None:
    for planning_style in (True, False):
        prompt = master_prompt_module.build_master_prompt(
            planning_style=planning_style,
            master_prompt_path=".agent/tmp/development_master_prompt.md",
            product_criteria_path="PROMPT.md",
            current_plan_path=None if planning_style else ".agent/PLAN.md",
        )

        assert "{%" not in prompt
        assert "{{" not in prompt
        assert "*** UNATTENDED MODE ***" in prompt
