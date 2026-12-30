from __future__ import annotations

from pathlib import Path

import pytest

import ralph.prompts
from ralph.config.enums import AgentTransport
from ralph.prompts.master_prompt import build_master_prompt

_UNATTENDED = (
    Path(ralph.prompts.__file__).parent / "templates" / "shared" / "_unattended_mode.jinja"
)

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_every_unattended_prompt_steers_search_away_from_recursive_grep": (
        "the advice now begins with the MCP search tool, so the shell advice starts mid-sentence"
    ),
}


def test_every_unattended_prompt_steers_search_away_from_recursive_grep() -> None:
    text = " ".join(_UNATTENDED.read_text(encoding="utf-8").split())
    assert "search with `git grep` or `rg`" in text
    assert "named pipe" in text


@pytest.mark.parametrize(
    ("transport", "name"),
    [
        (AgentTransport.CLAUDE, "`mcp__ralph__grep_files`"),
        (AgentTransport.CODEX, "`mcp__ralph__grep_files`"),
        (AgentTransport.OPENCODE, "`ralph_grep_files`"),
        (AgentTransport.AGY, "`grep_files`"),
    ],
)
def test_the_master_prompt_names_the_search_tool_as_the_client_sees_it(
    transport: AgentTransport, name: str
) -> None:
    prompt = build_master_prompt(
        planning_style=False,
        master_prompt_path="master.md",
        product_criteria_path="criteria.md",
        transport=transport,
    )

    assert f"Search file contents with {name}" in prompt
