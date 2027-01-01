from __future__ import annotations

import pytest

from ralph.agents.timeout_clock import FakeClock
from ralph.pipeline.effect_executor import (
    AgentEffectDependencies,
    current_agent_effect_dependencies,
    install_agent_effect_dependencies,
)
from ralph.pipeline.integration_actions import (
    current_clock,
    install_executors,
    system_clock_active,
)


@pytest.mark.parametrize("_run", ["first", "second"])
def test_what_one_test_leaves_installed_is_gone_in_the_next(_run: str) -> None:
    left = FakeClock()

    assert current_agent_effect_dependencies() == AgentEffectDependencies()
    assert system_clock_active()

    install_agent_effect_dependencies(agent_runner=lambda *_args, **_kwargs: None)
    install_executors(clock=left)

    assert current_agent_effect_dependencies().agent_runner is not None
    assert current_clock() is left
