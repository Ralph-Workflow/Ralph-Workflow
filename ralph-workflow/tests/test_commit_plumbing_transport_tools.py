from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.config.enums import AgentTransport
from ralph.config.models import AgentConfig
from ralph.pipeline.plumbing.commit_plumbing import (
    _commit_prompt_for_agent,
    _submit_artifact_tool_names_for_transport,
)
from ralph.prompts.commit_evidence import CommitEvidenceBundle
from ralph.prompts.template_registry import TemplateRegistry

if TYPE_CHECKING:
    from pathlib import Path

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_submit_tool_name_matches_transport": (
        "cursor-agent builds a name from the server name, a hyphen and the listed name; the long name is no longer listed"
    ),
    "test_commit_prompt_qualifies_every_state_changing_tool": (
        "cursor-agent builds a name from the server name, a hyphen and the listed name; the long name is no longer listed"
    ),
}


@pytest.mark.parametrize(
    ("transport", "expected"),
    [
        (AgentTransport.CLAUDE, "mcp__ralph__ralph_submit_md_artifact"),
        (AgentTransport.CODEX, "mcp__ralph__ralph_submit_md_artifact"),
        (AgentTransport.CURSOR, "ralph-ralph_submit_md_artifact"),
        (AgentTransport.OPENCODE, "ralph_ralph_submit_md_artifact"),
    ],
)
def test_submit_tool_name_matches_transport(
    transport: AgentTransport,
    expected: str,
) -> None:
    assert _submit_artifact_tool_names_for_transport(transport)[0] == expected


@pytest.mark.parametrize(
    ("transport", "tool_prefix"),
    [
        (AgentTransport.CLAUDE, "mcp__ralph__"),
        (AgentTransport.CODEX, "mcp__ralph__"),
        (AgentTransport.CURSOR, "ralph-"),
        (AgentTransport.OPENCODE, "ralph_"),
    ],
)
def test_commit_prompt_qualifies_every_state_changing_tool(
    tmp_path: Path,
    transport: AgentTransport,
    tool_prefix: str,
) -> None:
    prompt = _commit_prompt_for_agent(
        AgentConfig(cmd="agent", transport=transport, json_parser="generic"),
        CommitEvidenceBundle(
            diff="diff --git a/app.py b/app.py\n+hello",
            changed_files=("app.py",),
            change_areas=("app.py",),
            verification_hints=(),
            public_behavior_paths=(),
        ),
        template_registry=TemplateRegistry(),
        repo_root=tmp_path,
    )

    assert f"{tool_prefix}ralph_submit_md_artifact" in prompt
    assert f"{tool_prefix}declare_complete" in prompt
    assert f"{tool_prefix}write_file" in prompt
    assert f'`{tool_prefix}declare_complete(summary="commit_message")`' in prompt
    guidance_heading = (
        "## Write the message first"
        if transport is AgentTransport.OPENCODE
        else "## WRITE THE MESSAGE FIRST"
    )
    assert prompt.index(guidance_heading) < prompt.index("## Document shape")
