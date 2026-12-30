from __future__ import annotations

import os
from io import StringIO
from pathlib import Path

import pytest
from loguru import logger
from rich.console import Console

from ralph.agents.invoke import AgentInvocationError, InvokeOptions, invoke_agent
from ralph.config.enums import AgentTransport
from ralph.config.general_config import GeneralConfig
from ralph.config.models import AgentConfig, UnifiedConfig
from ralph.display.context import make_display_context
from ralph.mcp.protocol.env import MCP_ENDPOINT_ENV
from ralph.phases.required_artifacts import resolve_phase_required_artifact
from ralph.pipeline.effect_executor import execute_agent_effect
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.policy import loader as policy_loader
from ralph.policy.loader import load_policy
from ralph.workspace.scope import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps
from tests._session_fake_mcp_bridge import _FakeMcpBridge
from tests._session_registry_factory import _RegistryFactory

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(20)]


_FAKE_SECRETS = "Bearer ya29.FAKE-ACCESS-0001 refresh_token=1//FAKE-REFRESH-0002"
_LOG = ".gemini/antigravity-cli/cli.log"
_PRIVATE_RUN = {MCP_ENDPOINT_ENV: "http://127.0.0.1:9/mcp"}


def _agent(tmp_path: Path, script: str) -> Path:
    agent = tmp_path / "bin" / "agy"
    agent.parent.mkdir()
    agent.write_text(f"#!/bin/sh\n{script}\nexit 0\n", encoding="utf-8")
    agent.chmod(0o755)
    return agent


def _failure(
    tmp_path: Path,
    script: str,
    extra_env: dict[str, str] | None = None,
) -> str:
    (Path(os.environ["HOME"]) / _LOG).parent.mkdir(parents=True, exist_ok=True)
    agent = _agent(tmp_path, script)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    prompt = workspace / "PROMPT.md"
    prompt.write_text("do the work", encoding="utf-8")

    with pytest.raises(AgentInvocationError) as failure:
        list(
            invoke_agent(
                AgentConfig(cmd=str(agent), transport=AgentTransport.AGY),
                str(prompt),
                options=InvokeOptions(
                    workspace_path=workspace,
                    extra_env=_PRIVATE_RUN if extra_env is None else extra_env,
                    requires_completion_evidence=True,
                ),
            )
        )
    return str(failure.value)


@pytest.mark.parametrize(
    ("logged", "cause"),
    [
        ("Failed to get OAuth token", "authentication required"),
        ("RESOURCE_EXHAUSTED (code 429). Resets in 2h54m12s.", "exhausted (resets in 2h54m12s)"),
        ("Failed to resolve model flag", "requested model is unavailable"),
    ],
)
def test_a_silent_provider_is_explained_by_the_log_in_its_private_home(
    tmp_path: Path, logged: str, cause: str
) -> None:
    message = _failure(
        tmp_path,
        f'printf "%s\\n" "{_FAKE_SECRETS}" "{logged}" >> "$HOME/{_LOG}"',
    )

    assert cause in message
    assert "FAKE" not in message


def test_a_silent_provider_without_a_known_cause_is_reported_as_silent(tmp_path: Path) -> None:
    message = _failure(tmp_path, ":")

    assert "returned empty stdout; cause unknown" in message
    assert "without required completion evidence" in message


def test_another_run_that_writes_to_the_operators_log_never_explains_a_private_run(
    tmp_path: Path,
) -> None:
    operator_log = Path(os.environ["HOME"]) / _LOG
    operator_log.parent.mkdir(parents=True, exist_ok=True)

    message = _failure(tmp_path, f'echo "RESOURCE_EXHAUSTED (code 429)" >> "{operator_log}"')

    assert "RESOURCE_EXHAUSTED" in operator_log.read_text(encoding="utf-8")
    assert "exhausted" not in message
    assert "cause unknown" in message


@pytest.mark.parametrize("operator_home_is_passed_on", [False, True])
def test_a_run_in_the_operators_home_never_reads_the_operators_log(
    tmp_path: Path, operator_home_is_passed_on: bool
) -> None:
    log = Path(os.environ["HOME"]) / _LOG
    extra_env = {"HOME": os.environ["HOME"]} if operator_home_is_passed_on else {}

    message = _failure(
        tmp_path,
        f'echo "RESOURCE_EXHAUSTED (code 429)" > "{log}.new"; ln -sf "{log}.new" "{log}"',
        extra_env=extra_env,
    )

    assert "RESOURCE_EXHAUSTED" in log.read_text(encoding="utf-8")
    assert "exhausted" not in message
    assert "cause unknown" in message


@pytest.mark.parametrize(
    ("logged", "cause", "is_retried"),
    [
        ("RESOURCE_EXHAUSTED (code 429)", "API quota is exhausted", False),
        ("Failed to get OAuth token", "its login failed", True),
    ],
)
def test_nothing_from_the_log_reaches_the_pane_a_prompt_or_a_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, logged: str, cause: str, is_retried: bool
) -> None:
    received = tmp_path / "received"
    agent = _agent(
        tmp_path,
        f'printf "%s\\n" "{_FAKE_SECRETS}" "{logged}" >> "$HOME/{_LOG}"\n'
        f'printf "%s\\n" "$@" >> "{received}"',
    )
    monkeypatch.setenv("PATH", f"{agent.parent}{os.pathsep}{os.environ['PATH']}")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    prompt = workspace / "PROMPT.md"
    prompt.write_text(
        'Submit with `ralph_submit_md_artifact`, `artifact_type` set to "plan".',
        encoding="utf-8",
    )
    pane = StringIO()
    ralph_log = StringIO()
    display_context = make_display_context(
        console=Console(file=pane, force_terminal=False, width=2000), env={"CI": "1"}
    )
    _RegistryFactory._agent_config = AgentConfig(cmd=agent.name, transport=AgentTransport.AGY)
    sink = logger.add(ralph_log, level="TRACE")
    try:
        execute_agent_effect(
            InvokeAgentEffect(agent_name="agy", phase="planning", prompt_file=str(prompt)),
            UnifiedConfig(general=GeneralConfig(max_retries=1, max_same_agent_retries=1)),
            make_test_pipeline_deps(
                display_context=display_context,
                bridge=_FakeMcpBridge(),
                registry_factory=_RegistryFactory.from_config,
                artifact_requirements_resolver=resolve_phase_required_artifact,
            ),
            WorkspaceScope(workspace),
            display_context=display_context,
            invoke_agent=invoke_agent,
            agent_invocation_error=AgentInvocationError,
            policy_bundle=load_policy(Path(policy_loader.__file__).parent / "defaults"),
            attempt_finalizer=None,
        )
    finally:
        logger.remove(sink)

    files = [path for path in workspace.rglob("*") if path.is_file()]
    assert received.is_file()
    shown = pane.getvalue() + ralph_log.getvalue()
    assert f"without output because {cause}" in shown or f"logged that its {cause}" in shown
    assert ("The previous attempt" in received.read_text(encoding="utf-8")) is is_retried
    for text in (
        shown,
        *(path.read_text(encoding="utf-8", errors="replace") for path in (received, *files)),
    ):
        assert "FAKE" not in text
