from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ralph.agents.invoke import AgentInvocationError
from ralph.config.models import AgentConfig, GeneralConfig, UnifiedConfig
from ralph.display.context import make_display_context
from ralph.pipeline import effect_executor as effect_executor_module
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.workspace import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps

if TYPE_CHECKING:
    import pytest

_LOGINS = (
    (".claude/.credentials.json", b'{"claudeAiOauth":{"accessToken":"a"}}'),
    (".codex/auth.json", b'{"tokens":{"access_token":"b"}}'),
    (".config/cursor/auth.json", b'{"accessToken":"c"}'),
)


def _registry_factory(config: object) -> object:
    del config
    agent_config = AgentConfig(cmd="opencode", output_flag="--json")

    class _Registry:
        def get(self, name: str) -> AgentConfig | None:
            del name
            return agent_config

    return _Registry()


def _run_attempt(tmp_path: Path, agent_action: object) -> list[str]:
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    def fake_materialize_master_prompt(
        workspace_root: Path,
        name: str,
        default_product_criteria: str | None = None,
        worker_namespace: Path | None = None,
    ) -> str:
        del workspace_root, name, default_product_criteria, worker_namespace
        return str(tmp_path / "MASTER_PROMPT.md")

    errors: list[str] = []
    sink = effect_executor_module.logger.add(
        lambda message: errors.append(str(message)), level="ERROR", format="{message}"
    )
    try:
        effect_executor_module.execute_agent_effect(
            InvokeAgentEffect(agent_name="opencode/x", phase="development", prompt_file="dev.md"),
            UnifiedConfig(general=GeneralConfig(agent_idle_timeout_seconds=300.0)),
            make_test_pipeline_deps(
                display_context=make_display_context(),
                master_prompt_materializer=fake_materialize_master_prompt,
                registry_factory=_registry_factory,
            ),
            WorkspaceScope(workspace),
            display_context=make_display_context(),
            invoke_agent=agent_action,
            agent_invocation_error=AgentInvocationError,
            attempt_finalizer=None,
        )
    finally:
        effect_executor_module.logger.remove(sink)
    return errors


def _seed_logins(home: Path) -> None:
    for relative, payload in _LOGINS:
        (home / relative).parent.mkdir(parents=True, exist_ok=True)
        (home / relative).write_bytes(payload)


def test_an_agent_attempt_that_deletes_the_hosts_vendor_logins_gets_them_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    _seed_logins(home)
    monkeypatch.setenv("HOME", str(home))

    def agent_imports_every_login(*_args: object, **_kwargs: object) -> list[str]:
        for relative, _payload in _LOGINS:
            (home / relative).unlink()
        return []

    errors = _run_attempt(tmp_path, agent_imports_every_login)

    for relative, payload in _LOGINS:
        assert (home / relative).read_bytes() == payload, relative
    assert any(".claude/.credentials.json" in line and "opencode/x" in line for line in errors), (
        errors
    )


def test_a_login_the_vendor_refreshed_during_the_attempt_is_left_as_refreshed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    _seed_logins(home)
    monkeypatch.setenv("HOME", str(home))
    refreshed = b'{"claudeAiOauth":{"accessToken":"rotated"}}'

    def vendor_refreshes_its_token(*_args: object, **_kwargs: object) -> list[str]:
        (home / ".claude/.credentials.json").write_bytes(refreshed)
        return []

    errors = _run_attempt(tmp_path, vendor_refreshes_its_token)

    assert (home / ".claude/.credentials.json").read_bytes() == refreshed
    assert not any("credentials" in line for line in errors), errors
