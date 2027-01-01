from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from ralph.mcp.tools.client_tool_names import TOOL_NAME_PREFIX_PLACEHOLDER
from ralph.pipeline.conflict_resolution.prompt import render_conflict_prompt
from ralph.pipeline.conflict_resolution.sight import ConflictKind

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_the_agent_is_told_not_to_run_git": (
        "the ban contradicted the read-only git tools the same prompt lists, and an agent "
        "wrote its own git object reader to obey it; test_the_agent_may_read_with_git_but_not_"
        "change_anything still pins that every git command that is not read-only is denied, "
        "with the usual ones named, and that reading is allowed"
    ),
    "test_exiting_without_declare_complete_is_stated_to_be_a_failed_round": (
        "the prompt is written before the agent is chosen, so it marks where the prefix goes; "
        "each agent's own names are filled in when it starts"
    ),
    "test_the_brokered_mcp_tool_surface_is_stated": (
        "the prompt is written before the agent is chosen, so it marks where the prefix goes; "
        "each agent's own names are filled in when it starts"
    ),
    "test_conflict_prompt_leads_with_a_persisted_validation_hint_without_consuming_it": (
        "the resolver's MCP session writes its validation hints under its own "
        "rebase_conflict_resolution drain, so the prompt reads that file; the development "
        "drain's file belongs to development and carries publication-gate feedback"
    ),
    "test_the_rebase_variant_states_the_unlisted_path_enforcement": (
        "the rebase loop reverts an unrequested edit and keeps the in-scope resolution "
        "(it rejects only when the revert itself fails), so the prompt now states that "
        "enforcement instead of an unconditional rejection"
    ),
}

_CONFLICTED = ("src/alpha.py", "docs/beta.md")


def _conflicted_section(rendered: str) -> str:
    marker = "## Conflicted files"
    start = rendered.index(marker) + len(marker)
    rest = rendered[start:]
    next_heading = rest.find("\n## ")
    return rest if next_heading < 0 else rest[:next_heading]


def _stub_kinds(monkeypatch: pytest.MonkeyPatch, kinds: dict[str, ConflictKind]) -> None:
    monkeypatch.setattr(
        "ralph.pipeline.conflict_resolution.sight.classify_conflict_kinds",
        lambda _root, paths, entries=None: {path: kinds[path] for path in paths if path in kinds},
    )


def _render(
    tmp_path: Path,
    *,
    round_index: int = 1,
    surviving: tuple[str, ...] = (),
    conflicted: tuple[str, ...] = _CONFLICTED,
    strategy_history: tuple[str, ...] = (),
) -> str:
    prompt_path = render_conflict_prompt(
        root=tmp_path,
        target="main",
        conflicted_paths=conflicted,
        round_index=round_index,
        round_cap=3,
        surviving_marker_paths=surviving,
        strategy_history=strategy_history,
    )
    assert prompt_path is not None
    return prompt_path.read_text(encoding="utf-8")


def _render_rebase_stop(tmp_path: Path) -> str:
    prompt_path = render_conflict_prompt(
        root=tmp_path,
        target="main",
        conflicted_paths=_CONFLICTED,
        round_index=1,
        round_cap=3,
        surviving_marker_paths=(),
        replaying_commit_sha="0123456789abcdef",
        replaying_commit_subject="feat: the replayed commit",
        stop_index=1,
        stop_cap=10,
    )
    assert prompt_path is not None
    return prompt_path.read_text(encoding="utf-8")


def test_conflict_prompt_leads_with_a_persisted_validation_hint_without_consuming_it(
    tmp_path: Path,
) -> None:
    hint_path = tmp_path / ".agent" / "tmp" / "last_retry_error_rebase_conflict_resolution.txt"
    hint_path.parent.mkdir(parents=True)
    hint = "VALIDATION FAILURE\nCONFLICT001: unresolved marker"
    hint_path.write_text(hint, encoding="utf-8")

    rendered = _render(tmp_path)

    assert rendered.startswith(hint)
    assert hint_path.read_text(encoding="utf-8") == hint


def test_every_conflicted_path_appears(tmp_path: Path) -> None:
    rendered = _render(tmp_path)
    for path in _CONFLICTED:
        assert path in rendered


def test_target_branch_and_repo_root_appear(tmp_path: Path) -> None:
    rendered = _render(tmp_path)
    assert "main" in rendered
    assert str(tmp_path) in rendered


def test_completion_contract_is_stated(tmp_path: Path) -> None:
    rendered = _render(tmp_path)
    assert "declare_complete" in rendered


def test_exiting_without_declare_complete_is_stated_to_be_a_failed_round(
    tmp_path: Path,
) -> None:
    rendered = _render(tmp_path)
    assert f"WITHOUT calling `{TOOL_NAME_PREFIX_PLACEHOLDER}declare_complete`" in rendered
    assert "FAILED" in rendered


def test_the_standard_unattended_preamble_is_present(tmp_path: Path) -> None:
    assert "UNATTENDED MODE" in _render(tmp_path)


def test_the_preamble_forbids_killing_processes_by_name_or_pattern(tmp_path: Path) -> None:
    rendered = " ".join(_render(tmp_path).split())
    assert "Stop only processes you started, by their process ID" in rendered
    assert "never use `pkill`, `killall`" in rendered


def test_the_granted_capabilities_are_stated(tmp_path: Path) -> None:
    rendered = _render(tmp_path)
    assert "SESSION CAPABILITIES (Granted by Ralph Workflow)" in rendered
    assert "workspace.write_tracked" in rendered


def test_the_brokered_mcp_tool_surface_is_stated(tmp_path: Path) -> None:
    rendered = _render(tmp_path)
    assert "MCP TOOLS (Ralph Workflow Brokered)" in rendered
    assert f"`{TOOL_NAME_PREFIX_PLACEHOLDER}write_file`" in rendered


def test_the_preamble_does_not_offer_artifact_submission(tmp_path: Path) -> None:
    rendered = _render(tmp_path)
    assert "ARTIFACT SUBMISSION" not in rendered
    assert "submit_artifact" not in rendered
    assert "declare_complete" in rendered


def test_editing_an_unlisted_path_is_forbidden_outright(tmp_path: Path) -> None:
    rendered = _render(tmp_path)
    assert 'Do not modify ANY file that is not listed under "Conflicted files"' in rendered
    assert "strictly required" not in rendered


def test_the_rebase_variant_states_the_unlisted_path_enforcement(
    tmp_path: Path,
) -> None:
    assert "tracked path is reverted before the rebase continues" in _render_rebase_stop(tmp_path)


def test_the_endpoint_merge_variant_claims_no_unenforced_gate(
    tmp_path: Path,
) -> None:
    assert "re-reads the worktree after you return" not in _render(tmp_path)


def test_round_counter_is_rendered(tmp_path: Path) -> None:
    assert "Round 2 of 3" in _render(tmp_path, round_index=2)


def test_first_round_carries_no_surviving_marker_feedback(tmp_path: Path) -> None:
    rendered = _render(tmp_path, round_index=1, surviving=())
    assert "Why this round exists" not in rendered


def test_later_round_names_the_surviving_files(tmp_path: Path) -> None:
    rendered = _render(tmp_path, round_index=2, surviving=("src/alpha.py",))
    assert "Why this round exists" in rendered
    assert "src/alpha.py" in rendered


def test_prompt_carries_durable_strategy_history(tmp_path: Path) -> None:
    rendered = _render(
        tmp_path,
        strategy_history=(
            "rebase_resolver: unresolved shared.txt",
            "refresh_retry: target moved",
        ),
    )

    assert "Earlier integration strategies" in rendered
    assert "rebase_resolver: unresolved shared.txt" in rendered
    assert "refresh_retry: target moved" in rendered


def test_prompt_carries_no_project_payload(tmp_path: Path) -> None:
    rendered = _render(tmp_path, round_index=2, surviving=("src/alpha.py",))
    for forbidden in ("PROMPT.md", "PLAN.md", ".agent/PLAN.md"):
        assert forbidden not in rendered


def test_prompt_carries_none_of_the_in_graph_payload_headings(
    tmp_path: Path,
) -> None:
    rendered = _render(tmp_path, round_index=2, surviving=("src/alpha.py",))
    for heading in (
        "## Payload",
        "## Task",
        "EXECUTION PLAN",
        "ORIGINAL REQUEST",
        "PRODUCT_CRITERIA.md",
    ):
        assert heading not in rendered


def test_unlistable_conflicts_fall_back_to_a_search_instruction(
    tmp_path: Path,
) -> None:
    rendered = _render(tmp_path, conflicted=())
    assert "could not be listed" in rendered


def test_prompt_includes_text_delete_modify_and_declared_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kinds = {
        "text.py": ConflictKind.TEXT,
        "deleted.py": ConflictKind.DELETE_MODIFY,
        "mode.py": ConflictKind.DECLARED_DECISION,
    }
    _stub_kinds(monkeypatch, kinds)
    section = _conflicted_section(_render(tmp_path, conflicted=tuple(kinds)))
    assert "`text.py`" in section
    assert "`deleted.py`" in section
    assert "choose delete or keep the modified content" in section
    assert "`mode.py`" in section


def test_prompt_excludes_gitlink_binary_append_only_and_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kinds = {
        "keep.py": ConflictKind.TEXT,
        "vendor": ConflictKind.GITLINK,
        "blob.bin": ConflictKind.BINARY,
        "log.txt": ConflictKind.APPEND_ONLY,
        "odd": ConflictKind.OTHER,
    }
    _stub_kinds(monkeypatch, kinds)
    section = _conflicted_section(_render(tmp_path, conflicted=tuple(kinds)))
    assert "`keep.py`" in section
    for path in ("vendor", "blob.bin", "log.txt", "odd"):
        assert f"`{path}`" not in section


@pytest.mark.parametrize("render", [_render, _render_rebase_stop])
def test_the_agent_may_read_with_git_but_not_change_anything(
    tmp_path: Path, render: Callable[[Path], str]
) -> None:
    rendered = " ".join(render(tmp_path).split())
    assert "Read-only git tools are allowed. Every other git command is denied." in rendered
    assert (
        "DO NOT stage, commit, stash, reset, restore, clean, push, rebase, abort the merge or "
        "change refs: that is Ralph Workflow's job."
    ) in rendered
    assert "the read-only git tools, the file, its neighbours" in rendered
    assert "forbid writes, git commands that change anything" in rendered
    assert "denied to" not in rendered
    assert "DO NOT run any git command" not in rendered


def test_the_rendered_prompt_names_the_target_and_every_conflicted_path(
    tmp_path: Path,
) -> None:
    rendered = _render(tmp_path, conflicted=("a/one.py", "b/two.md", "c/three.txt"))
    assert "main" in rendered
    for path in ("a/one.py", "b/two.md", "c/three.txt"):
        assert path in rendered


def test_rendering_is_idempotent_for_the_same_round(tmp_path: Path) -> None:
    first = _render(tmp_path)
    second = _render(tmp_path)
    assert first == second


def test_the_shipped_skills_guidance_is_present(tmp_path: Path) -> None:
    rendered = _render(tmp_path)

    assert "SHIPPED SKILLS" in rendered
    assert "use only task-relevant skills" in rendered.lower()
    assert "do not search unrelated skill directories" in rendered.lower()


def test_the_skills_block_does_not_displace_the_completion_contract(
    tmp_path: Path,
) -> None:
    rendered = _render(tmp_path)

    assert "declare_complete" in rendered
    assert 'Do not modify ANY file that is not listed under "Conflicted files"' in rendered


def test_the_skills_block_does_not_widen_the_conflict_only_context(
    tmp_path: Path,
) -> None:
    rendered = _render(tmp_path, round_index=2, surviving=("src/alpha.py",))

    for forbidden in (
        "PROMPT.md",
        "PLAN.md",
        ".agent/PLAN.md",
        "## Payload",
        "## Task",
        "EXECUTION PLAN",
        "ORIGINAL REQUEST",
        "PRODUCT_CRITERIA.md",
        "ANALYSIS FEEDBACK",
    ):
        assert forbidden not in rendered


def test_conflict_resolution_leaves_the_full_gate_to_ralph_workflow(tmp_path: Path) -> None:
    rendered = _render(tmp_path)

    assert "DO NOT run the project's full gate or whole test suite" in rendered
    assert "do not let a\n  subagent run it" in rendered
    assert "bounded probe of the\n  listed files" in rendered


def test_the_advice_on_long_commands_does_not_ask_the_resolver_for_the_check(
    tmp_path: Path,
) -> None:
    rendered = _render(tmp_path)

    assert "If you run the project check or another long command, use " in rendered
    assert "Run the project check" not in rendered
    assert "DO NOT run the project's full gate or whole test suite" in rendered
