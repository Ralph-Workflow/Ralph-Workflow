from __future__ import annotations

import pytest

from ralph.mcp.protocol.capability_mapping import SessionDrain
from ralph.prompts.developer import (
    DeveloperPromptInputs,
    prompt_developer_iteration_xml_with_context,
)
from ralph.prompts.template_context import TemplateContext
from ralph.prompts.template_variables import SessionCapabilities
from ralph.workspace import MemoryWorkspace

_COMMAND = "grep ^full /sys/fs/cgroup/run/memory.pressure"
_TEMPLATES = (
    "developer_iteration.jinja",
    "developer_iteration_continuation.jinja",
    "developer_iteration_fallback.jinja",
)


def _prompt(template: str, command: str) -> str:
    return prompt_developer_iteration_xml_with_context(
        TemplateContext.default(),
        DeveloperPromptInputs(
            prompt_content="Build it", plan_content="1. Build", memory_watch_command=command
        ),
        MemoryWorkspace(),
        SessionCapabilities.defaults_for_drain(SessionDrain.DEVELOPMENT),
        template_name=template,
    )


@pytest.mark.parametrize("template", _TEMPLATES)
def test_the_prompt_names_the_command_where_memory_is_limited(template: str) -> None:
    prompt = _prompt(template, _COMMAND)

    assert f"`{_COMMAND}`" in prompt
    assert "`avg60` and `avg300`" in prompt
    assert "only a person can raise it. If it passes, say so and go on." in prompt


@pytest.mark.parametrize("template", _TEMPLATES)
def test_without_a_limit_the_prompt_stays_as_it_was(template: str) -> None:
    prompt = _prompt(template, "")

    assert "run each step that was cut off once on its own. If it passes, say so" in prompt
    assert "memory ran short" not in prompt
