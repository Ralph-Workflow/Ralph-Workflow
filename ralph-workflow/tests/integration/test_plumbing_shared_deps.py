from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, call, patch

import pytest

from ralph.agents.registry import AgentRegistry
from ralph.cli.commands import commit as commit_module
from ralph.cli.commands._commit_chain_config import CommitChainConfig
from ralph.config.enums import AgentTransport, JsonParserType
from ralph.config.models import AgentConfig, UnifiedConfig
from ralph.display.context import make_display_context
from ralph.mcp.multimodal.capabilities import MultimodalModelIdentity
from ralph.pipeline.events import PipelineEvent
from ralph.pipeline.factory import PipelineDeps
from ralph.pipeline.plumbing import commit_plumbing as commit_plumbing_module
from ralph.pipeline.plumbing import smoke_plumbing as smoke_plumbing_module
from ralph.pipeline.session_bridge import build_session_bridge
from ralph.pipeline.work_unit import WorkUnit
from ralph.policy.models import AgentsPolicy
from ralph.testing.fake_agent_executor import FakeAgentExecutor, FakeRun
from ralph.workspace.memory import MemoryWorkspace
from ralph.workspace.scope import WorkspaceScope

if TYPE_CHECKING:
    from pytest import MonkeyPatch

    from ralph.display.context import DisplayContext
    from ralph.pro_support.hooks import ProPipelineHooks

RALPH_TEST_CHANGE_REASONS = {
    "test_commit_bridge_is_tagged_with_the_restricted_chain_transport": (
        "the agents of a commit chain no longer share one server, so there is no shared server to "
        "tag with the strictest transport; "
        "test_each_agent_of_a_mixed_commit_chain_gets_a_server_for_its_own_transport checks that "
        "each agent gets a server for its own transport and that each server is shut down"
    ),
}


def _fake_display_context() -> DisplayContext:
    return make_display_context(env={"NO_COLOR": "1", "COLUMNS": "120"})


def _make_mixed_commit_chain_config() -> CommitChainConfig:
    registry = AgentRegistry()
    registry.register(
        "claude-headless",
        AgentConfig(
            cmd="claude -p",
            output_flag="--output-format=stream-json",
            json_parser=JsonParserType.CLAUDE,
            transport=AgentTransport.CLAUDE,
        ),
    )
    registry.register(
        "codex",
        AgentConfig(cmd="codex", transport=AgentTransport.CODEX),
    )
    return CommitChainConfig(
        registry=registry,
        agents=["claude-headless", "codex"],
        verbose=False,
        agents_policy=AgentsPolicy(),
    )


def _make_commit_chain_config() -> CommitChainConfig:
    registry = AgentRegistry()
    registry.register(
        "claude-headless",
        AgentConfig(
            cmd="claude -p",
            output_flag="--output-format=stream-json",
            yolo_flag="--permission-mode auto",
            json_parser=JsonParserType.CLAUDE,
            transport=AgentTransport.CLAUDE,
        ),
    )
    return CommitChainConfig(
        registry=registry,
        agents=["claude-headless"],
        verbose=False,
        agents_policy=AgentsPolicy(),
    )


def _fake_commit_prompt(_diff: str, **kwargs: object) -> str:
    del _diff, kwargs
    return "commit prompt"


def _fake_commit_prompt_for_opencode(
    _diff: str,
    *,
    _submit_artifact_tool_name: str,
    **kwargs: object,
) -> str:
    del _diff, _submit_artifact_tool_name, kwargs
    return "commit prompt"


def _exercise_fake_executor_seam(agent_name: str) -> None:
    unit = WorkUnit(
        unit_id=agent_name,
        description="plumbing integration work",
        allowed_directories=["tmp"],
    )
    executor = FakeAgentExecutor(
        runs={
            agent_name: FakeRun(
                outputs=["fake agent output"],
                exit_code=0,
                duration_ms=1,
            )
        }
    )
    asyncio.run(
        executor.run(
            unit,
            on_output=lambda _line: None,
            on_status=lambda _status: None,
        )
    )


def test_commit_plumbing_uses_shared_pipeline_deps_path(
    monkeypatch: MonkeyPatch,
) -> None:
    workspace_root = Path("/workspace")
    display_context = _fake_display_context()
    bridge = MagicMock()
    bridge_factory_mock = MagicMock(return_value=bridge)
    shared_deps = PipelineDeps(
        display_context=display_context,
        bridge_factory=bridge_factory_mock,
    )
    captured_execute_calls: list[dict[str, object]] = []

    def fake_execute_agent_effect(
        effect: object,
        config: UnifiedConfig,
        pipeline_deps: PipelineDeps,
        workspace_scope: object,
        **kwargs: object,
    ) -> PipelineEvent:
        del workspace_scope, kwargs
        captured_execute_calls.append({"config": config, "pipeline_deps": pipeline_deps})
        _exercise_fake_executor_seam("commit-agent")
        return PipelineEvent.AGENT_SUCCESS

    recording_factory = _RecordingPipelineFactoryForSharedDeps(shared_deps)

    monkeypatch.setattr(
        commit_plumbing_module,
        "DefaultPipelineFactory",
        lambda: recording_factory,
    )
    monkeypatch.setattr(
        commit_plumbing_module,
        "execute_agent_effect",
        fake_execute_agent_effect,
    )
    monkeypatch.setattr(
        commit_plumbing_module,
        "prompt_commit_message",
        _fake_commit_prompt,
    )
    monkeypatch.setattr(
        commit_plumbing_module,
        "prompt_commit_message_for_opencode",
        _fake_commit_prompt_for_opencode,
    )

    with (
        patch.object(commit_module, "delete_commit_message_artifacts") as mock_delete,
        patch.object(
            commit_module,
            "read_commit_message_artifact",
            return_value="feat: shared deps commit",
        ) as mock_read,
        patch.object(
            commit_module,
            "write_commit_prompt_file",
            return_value="PROMPT.md",
        ),
    ):
        result = commit_plumbing_module.run_commit_plumbing(
            diff="diff --git a/x b/x",
            repo_root=workspace_root,
            chain_config=_make_commit_chain_config(),
            display_context=display_context,
        )

    assert result.message == "feat: shared deps commit"
    assert len(recording_factory.calls) == 1
    assert recording_factory.calls[0]["display_context"] is display_context
    assert len(captured_execute_calls) == 1

    executed_deps = captured_execute_calls[0]["pipeline_deps"]
    assert isinstance(executed_deps, PipelineDeps)
    assert executed_deps.display_context is display_context
    assert executed_deps.bridge_factory is bridge_factory_mock
    assert callable(executed_deps.registry_factory)
    assert callable(executed_deps.artifact_requirements_resolver)

    bridge_factory_mock.assert_called_once_with(
        workspace_root=workspace_root,
        drain="commit",
        agents_policy=_make_commit_chain_config().agents_policy,
        session_id_prefix="commit",
        model_identity=None,
        transport=AgentTransport.CLAUDE,
    )
    assert bridge.shutdown.call_count == 1
    mock_delete.assert_called_once_with(workspace_root)
    mock_read.assert_called_once_with(workspace_root)


def test_each_agent_of_a_mixed_commit_chain_gets_a_server_for_its_own_transport(
    monkeypatch: MonkeyPatch,
) -> None:
    workspace_root = Path("/workspace")
    display_context = _fake_display_context()
    bridge = MagicMock()
    bridge_factory_mock = MagicMock(return_value=bridge)
    shared_deps = PipelineDeps(
        display_context=display_context,
        bridge_factory=bridge_factory_mock,
    )
    captured_execute_calls: list[dict[str, object]] = []

    def fake_execute_agent_effect(
        effect: object,
        config: UnifiedConfig,
        pipeline_deps: PipelineDeps,
        workspace_scope: object,
        **kwargs: object,
    ) -> PipelineEvent:
        del workspace_scope, kwargs
        captured_execute_calls.append({"config": config, "pipeline_deps": pipeline_deps})
        _exercise_fake_executor_seam("commit-agent")
        return PipelineEvent.AGENT_SUCCESS

    recording_factory = _RecordingPipelineFactoryForSharedDeps(shared_deps)

    monkeypatch.setattr(
        commit_plumbing_module,
        "DefaultPipelineFactory",
        lambda: recording_factory,
    )
    monkeypatch.setattr(
        commit_plumbing_module,
        "execute_agent_effect",
        fake_execute_agent_effect,
    )
    monkeypatch.setattr(
        commit_plumbing_module,
        "prompt_commit_message",
        _fake_commit_prompt,
    )
    monkeypatch.setattr(
        commit_plumbing_module,
        "prompt_commit_message_for_opencode",
        _fake_commit_prompt_for_opencode,
    )

    def message_once_codex_has_its_server(root: Path) -> str | None:
        assert root == workspace_root
        served = [call.kwargs["transport"] for call in bridge_factory_mock.call_args_list]
        return "feat: shared deps commit" if served[-1] is AgentTransport.CODEX else None

    with (
        patch.object(commit_module, "delete_commit_message_artifacts"),
        patch.object(
            commit_module,
            "read_commit_message_artifact",
            side_effect=message_once_codex_has_its_server,
        ),
        patch.object(
            commit_module,
            "write_commit_prompt_file",
            return_value="PROMPT.md",
        ),
    ):
        result = commit_plumbing_module.run_commit_plumbing(
            diff="diff --git a/x b/x",
            repo_root=workspace_root,
            chain_config=_make_mixed_commit_chain_config(),
            display_context=display_context,
        )

    assert result.message == "feat: shared deps commit"
    assert len(recording_factory.calls) == 1
    assert recording_factory.calls[0]["display_context"] is display_context
    assert captured_execute_calls
    for captured in captured_execute_calls:
        executed_deps = captured["pipeline_deps"]
        assert isinstance(executed_deps, PipelineDeps)
        assert executed_deps.display_context is display_context
        assert executed_deps.bridge_factory is bridge_factory_mock
        assert callable(executed_deps.registry_factory)
        assert callable(executed_deps.artifact_requirements_resolver)

    assert bridge_factory_mock.call_args_list == [
        call(
            workspace_root=workspace_root,
            drain="commit",
            agents_policy=_make_mixed_commit_chain_config().agents_policy,
            session_id_prefix="commit",
            model_identity=None,
            transport=transport,
        )
        for transport in (AgentTransport.CLAUDE, AgentTransport.CODEX)
    ]
    assert bridge.shutdown.call_count == 2


class _FakeOutputPath(Path):
    def exists(self) -> bool:
        return True

    def unlink(self, missing_ok: bool = False) -> None:
        del missing_ok


def test_commit_default_bridge_forwards_model_identity(
    monkeypatch: MonkeyPatch,
) -> None:
    workspace_root = Path("/workspace")
    display_context = _fake_display_context()
    model_identity = MultimodalModelIdentity(provider="claude", model_id="sonnet")

    class FakeBridge:
        @property
        def run_id(self) -> str:
            return "fake-run-id"

        def agent_endpoint_uri(self) -> str:
            return "http://127.0.0.1:9999/mcp"

        def shutdown(self) -> None:
            return None

    captured_calls: list[dict[str, object]] = []

    def fake_start_commit_bridge(
        repo_root: Path,
        *,
        agents_policy: object = None,
        model_identity: object = None,
    ) -> FakeBridge:
        captured_calls.append(
            {
                "repo_root": repo_root,
                "agents_policy": agents_policy,
                "model_identity": model_identity,
            }
        )
        return FakeBridge()

    monkeypatch.setattr(
        commit_module,
        "start_commit_bridge",
        fake_start_commit_bridge,
    )

    def fake_execute_agent_effect(
        effect: object,
        config: UnifiedConfig,
        pipeline_deps: PipelineDeps,
        workspace_scope: object,
        **kwargs: object,
    ) -> PipelineEvent:
        del workspace_scope, kwargs
        _exercise_fake_executor_seam("commit-agent")
        return PipelineEvent.AGENT_SUCCESS

    monkeypatch.setattr(
        commit_plumbing_module,
        "execute_agent_effect",
        fake_execute_agent_effect,
    )
    monkeypatch.setattr(
        commit_plumbing_module,
        "prompt_commit_message",
        _fake_commit_prompt,
    )
    monkeypatch.setattr(
        commit_plumbing_module,
        "prompt_commit_message_for_opencode",
        _fake_commit_prompt_for_opencode,
    )

    shared_deps = PipelineDeps(
        display_context=display_context,
        bridge_factory=build_session_bridge,
        model_identity=model_identity,
    )

    with (
        patch.object(commit_module, "delete_commit_message_artifacts") as mock_delete,
        patch.object(
            commit_module,
            "read_commit_message_artifact",
            return_value="feat: model identity preserved",
        ) as mock_read,
        patch.object(
            commit_module,
            "write_commit_prompt_file",
            return_value="PROMPT.md",
        ),
    ):
        result = commit_plumbing_module.run_commit_plumbing(
            diff="diff --git a/x b/x",
            repo_root=workspace_root,
            chain_config=_make_commit_chain_config(),
            display_context=display_context,
            pipeline_deps=shared_deps,
        )

    assert result.message == "feat: model identity preserved"
    assert len(captured_calls) == 1
    assert captured_calls[0]["repo_root"] == workspace_root
    assert captured_calls[0]["model_identity"] is model_identity
    mock_delete.assert_called_once_with(workspace_root)
    mock_read.assert_called_once_with(workspace_root)


def test_smoke_plumbing_uses_shared_pipeline_deps_path(
    monkeypatch: MonkeyPatch,
) -> None:
    workspace = MemoryWorkspace()
    workspace.write("PROMPT.md", "smoke prompt")
    workspace_root = Path("/workspace")
    display_context = _fake_display_context()
    bridge = MagicMock()
    bridge_calls: list[dict[str, object]] = []

    def fake_bridge_factory(
        *,
        workspace_root: Path,
        drain: str,
        agents_policy: AgentsPolicy | None,
        session_id_prefix: str | None = None,
        **kwargs: object,
    ) -> MagicMock:
        bridge_calls.append(
            {
                "workspace_root": workspace_root,
                "drain": drain,
                "agents_policy": agents_policy,
                "session_id_prefix": session_id_prefix,
            }
        )
        del kwargs
        return bridge

    shared_deps = PipelineDeps(
        display_context=display_context,
        bridge_factory=fake_bridge_factory,
    )
    captured_execute_calls: list[dict[str, object]] = []

    def fake_execute_agent_effect(
        effect: object,
        config: UnifiedConfig,
        pipeline_deps: PipelineDeps,
        workspace_scope: object,
        **kwargs: object,
    ) -> PipelineEvent:
        del workspace_scope, kwargs
        captured_execute_calls.append({"config": config, "pipeline_deps": pipeline_deps})
        _exercise_fake_executor_seam("claude-haiku")
        return PipelineEvent.AGENT_SUCCESS

    def fake_read_smoke_result(_root: Path) -> dict[str, str]:
        return {"status": "passed", "summary": "ok"}

    def fake_resolve_workspace_scope(_start: Path | None) -> WorkspaceScope:
        return WorkspaceScope(workspace_root)

    monkeypatch.setattr(
        smoke_plumbing_module,
        "AgentRegistry",
        _make_fake_smoke_registry(),
    )
    monkeypatch.setattr(
        smoke_plumbing_module,
        "execute_agent_effect",
        fake_execute_agent_effect,
    )
    monkeypatch.setattr(
        smoke_plumbing_module,
        "read_smoke_test_result_artifact",
        fake_read_smoke_result,
    )
    monkeypatch.setattr(
        smoke_plumbing_module,
        "resolve_workspace_scope",
        fake_resolve_workspace_scope,
    )
    monkeypatch.setattr(
        smoke_plumbing_module,
        "_clear_smoke_artifact",
        lambda _root: None,
    )
    monkeypatch.setattr(
        smoke_plumbing_module,
        "is_artifact_submitted",
        lambda *args, **kwargs: True,
    )

    output_file = _FakeOutputPath("/workspace/tmp/interactive-claude-smoke/todo-list.js")

    result = smoke_plumbing_module.run_smoke_plumbing(
        config=UnifiedConfig(),
        workspace_root=workspace_root,
        agent_name="claude/haiku",
        prompt_file=Path(workspace.absolute_path("PROMPT.md")),
        output_file=output_file,
        display_context=display_context,
        pipeline_deps=shared_deps,
    )

    assert len(bridge_calls) == 1
    assert bridge_calls[0]["drain"] == "development"
    assert bridge_calls[0]["session_id_prefix"] == "smoke"
    assert bridge.shutdown.call_count == 1
    assert len(captured_execute_calls) == 1
    assert captured_execute_calls[0]["pipeline_deps"] is shared_deps
    assert result.artifact_submitted.holds is True


def test_commit_plumbing_resolves_display_context_from_pipeline_deps(
    monkeypatch: MonkeyPatch,
) -> None:
    workspace_root = Path("/workspace")
    deps_display_context = _fake_display_context()
    custom_resolver = MagicMock(return_value=None)
    bridge = MagicMock()
    bridge_factory_mock = MagicMock(return_value=bridge)
    shared_deps = PipelineDeps(
        display_context=deps_display_context,
        bridge_factory=bridge_factory_mock,
        artifact_requirements_resolver=custom_resolver,
    )
    captured_execute_calls: list[dict[str, object]] = []

    def fake_execute_agent_effect(
        effect: object,
        config: UnifiedConfig,
        pipeline_deps: PipelineDeps,
        workspace_scope: object,
        **kwargs: object,
    ) -> PipelineEvent:
        del effect, config, workspace_scope
        captured_execute_calls.append(
            {"pipeline_deps": pipeline_deps, "display_context": kwargs.get("display_context")}
        )
        return PipelineEvent.AGENT_SUCCESS

    monkeypatch.setattr(
        commit_plumbing_module,
        "execute_agent_effect",
        fake_execute_agent_effect,
    )
    monkeypatch.setattr(
        commit_plumbing_module,
        "prompt_commit_message",
        _fake_commit_prompt,
    )
    monkeypatch.setattr(
        commit_plumbing_module,
        "prompt_commit_message_for_opencode",
        _fake_commit_prompt_for_opencode,
    )

    with (
        patch.object(commit_module, "delete_commit_message_artifacts") as mock_delete,
        patch.object(
            commit_module,
            "read_commit_message_artifact",
            return_value="feat: deps display",
        ),
        patch.object(
            commit_module,
            "write_commit_prompt_file",
            return_value="PROMPT.md",
        ),
    ):
        result = commit_plumbing_module.run_commit_plumbing(
            diff="diff --git a/x b/x",
            repo_root=workspace_root,
            chain_config=_make_commit_chain_config(),
            pipeline_deps=shared_deps,
        )

    assert result.message == "feat: deps display"
    assert len(captured_execute_calls) == 1
    executed_deps = captured_execute_calls[0]["pipeline_deps"]
    assert isinstance(executed_deps, PipelineDeps)
    assert executed_deps.display_context is deps_display_context
    assert executed_deps.artifact_requirements_resolver is custom_resolver
    assert captured_execute_calls[0]["display_context"] is deps_display_context
    mock_delete.assert_called_once_with(workspace_root)


def test_smoke_plumbing_resolves_display_context_from_pipeline_deps(
    monkeypatch: MonkeyPatch,
) -> None:
    workspace = MemoryWorkspace()
    workspace.write("PROMPT.md", "smoke prompt")
    workspace_root = Path("/workspace")
    deps_display_context = _fake_display_context()
    bridge = MagicMock()
    bridge_calls: list[dict[str, object]] = []

    def fake_bridge_factory(
        *,
        workspace_root: Path,
        drain: str,
        agents_policy: AgentsPolicy | None,
        session_id_prefix: str | None = None,
        **kwargs: object,
    ) -> MagicMock:
        bridge_calls.append(
            {
                "workspace_root": workspace_root,
                "drain": drain,
                "agents_policy": agents_policy,
                "session_id_prefix": session_id_prefix,
            }
        )
        del kwargs
        return bridge

    shared_deps = PipelineDeps(
        display_context=deps_display_context,
        bridge_factory=fake_bridge_factory,
    )
    captured_execute_calls: list[dict[str, object]] = []

    def fake_execute_agent_effect(
        effect: object,
        config: UnifiedConfig,
        pipeline_deps: PipelineDeps,
        workspace_scope: object,
        **kwargs: object,
    ) -> PipelineEvent:
        del effect, config, workspace_scope
        captured_execute_calls.append(
            {"pipeline_deps": pipeline_deps, "display_context": kwargs.get("display_context")}
        )
        return PipelineEvent.AGENT_SUCCESS

    def fake_read_smoke_result(_root: Path) -> dict[str, str]:
        return {"status": "passed", "summary": "ok"}

    def fake_resolve_workspace_scope(_start: Path | None) -> WorkspaceScope:
        return WorkspaceScope(workspace_root)

    monkeypatch.setattr(
        smoke_plumbing_module,
        "AgentRegistry",
        _make_fake_smoke_registry(),
    )
    monkeypatch.setattr(
        smoke_plumbing_module,
        "execute_agent_effect",
        fake_execute_agent_effect,
    )
    monkeypatch.setattr(
        smoke_plumbing_module,
        "read_smoke_test_result_artifact",
        fake_read_smoke_result,
    )
    monkeypatch.setattr(
        smoke_plumbing_module,
        "resolve_workspace_scope",
        fake_resolve_workspace_scope,
    )
    monkeypatch.setattr(
        smoke_plumbing_module,
        "_clear_smoke_artifact",
        lambda _root: None,
    )
    monkeypatch.setattr(
        smoke_plumbing_module,
        "is_artifact_submitted",
        lambda *args, **kwargs: True,
    )

    output_file = _FakeOutputPath("/workspace/tmp/interactive-claude-smoke/todo-list.js")

    result = smoke_plumbing_module.run_smoke_plumbing(
        config=UnifiedConfig(),
        workspace_root=workspace_root,
        agent_name="claude/haiku",
        prompt_file=Path(workspace.absolute_path("PROMPT.md")),
        output_file=output_file,
        pipeline_deps=shared_deps,
    )

    assert len(bridge_calls) == 1
    assert bridge_calls[0]["drain"] == "development"
    assert bridge_calls[0]["session_id_prefix"] == "smoke"
    assert bridge.shutdown.call_count == 1
    assert len(captured_execute_calls) == 1
    executed_deps = captured_execute_calls[0]["pipeline_deps"]
    assert isinstance(executed_deps, PipelineDeps)
    assert executed_deps.display_context is deps_display_context
    assert captured_execute_calls[0]["display_context"] is deps_display_context
    assert result.artifact_submitted.holds is True


class _RecordingPipelineFactoryForSharedDeps:
    def __init__(self, deps: PipelineDeps) -> None:
        self._deps = deps
        self.calls: list[dict[str, object]] = []

    def build(
        self,
        config: UnifiedConfig,
        display_context: DisplayContext,
        *,
        model_identity: MultimodalModelIdentity | None = None,
        pro_hooks: ProPipelineHooks | None = None,
        **kwargs: object,
    ) -> PipelineDeps:
        del kwargs
        self.calls.append(
            {
                "config": config,
                "display_context": display_context,
                "model_identity": model_identity,
                "pro_hooks": pro_hooks,
            }
        )
        return self._deps


def _make_fake_smoke_registry() -> object:
    interactive = AgentConfig(
        cmd="claude",
        output_flag=None,
        yolo_flag="--dangerously-skip-permissions",
        json_parser=JsonParserType.CLAUDE,
        transport=AgentTransport.CLAUDE_INTERACTIVE,
    )

    class _FakeCatalog:
        def get(self, _name: str) -> None:
            return None

    class FakeRegistry:
        def __init__(self) -> None:
            self.catalog = _FakeCatalog()

        @classmethod
        def from_config(cls, _config: object) -> FakeRegistry:
            return cls()

        def get(self, name: str) -> AgentConfig | None:
            if name == "claude/haiku":
                return interactive
            return None

    return FakeRegistry


def test_default_commit_bridge_factory_forwards_transport(
    monkeypatch: MonkeyPatch,
) -> None:
    from ralph.pipeline.plumbing import commit_plumbing as commit_plumbing_module

    captured: dict[str, object] = {}

    def _fake_start_commit_bridge(
        repo_root: Path,
        *,
        agents_policy: object,
        model_identity: object = None,
        transport: object = None,
    ) -> object:
        del repo_root, agents_policy, model_identity
        captured["transport"] = transport
        return object()

    monkeypatch.setattr(
        commit_plumbing_module,
        "_resolve_commit_start_commit_bridge",
        lambda: _fake_start_commit_bridge,
    )

    commit_plumbing_module._default_commit_bridge_factory(
        workspace_root=Path("/workspace"),
        drain="commit",
        agents_policy=None,
        transport=AgentTransport.CODEX,
    )

    assert captured["transport"] is AgentTransport.CODEX


def test_commit_bridge_factory_does_not_retry_a_failing_starter(
    monkeypatch: MonkeyPatch,
) -> None:
    from ralph.pipeline.plumbing import commit_plumbing as commit_plumbing_module

    calls: list[object] = []

    def _failing_start_commit_bridge(
        repo_root: Path,
        *,
        agents_policy: object,
        model_identity: object = None,
        transport: object = None,
    ) -> object:
        del repo_root, agents_policy, model_identity
        calls.append(transport)
        raise TypeError("failure from inside the starter")

    monkeypatch.setattr(
        commit_plumbing_module,
        "_resolve_commit_start_commit_bridge",
        lambda: _failing_start_commit_bridge,
    )

    with pytest.raises(TypeError):
        commit_plumbing_module._default_commit_bridge_factory(
            workspace_root=Path("/workspace"),
            drain="commit",
            agents_policy=None,
            transport=AgentTransport.CODEX,
        )

    assert calls == [AgentTransport.CODEX], "the starter must be called exactly once"


def test_commit_bridge_factory_omits_arguments_a_narrow_starter_rejects(
    monkeypatch: MonkeyPatch,
) -> None:
    from ralph.pipeline.plumbing import commit_plumbing as commit_plumbing_module

    seen: dict[str, object] = {}

    def _narrow_start_commit_bridge(repo_root: Path, *, agents_policy: object) -> object:
        seen["repo_root"] = repo_root
        seen["agents_policy"] = agents_policy
        return object()

    monkeypatch.setattr(
        commit_plumbing_module,
        "_resolve_commit_start_commit_bridge",
        lambda: _narrow_start_commit_bridge,
    )

    commit_plumbing_module._default_commit_bridge_factory(
        workspace_root=Path("/workspace"),
        drain="commit",
        agents_policy=None,
        transport=AgentTransport.CODEX,
    )

    assert seen["repo_root"] == Path("/workspace")


def test_commit_bridge_factory_reads_wrapped_and_partial_starters(
    monkeypatch: MonkeyPatch,
) -> None:
    import functools

    from ralph.pipeline.plumbing import commit_plumbing as commit_plumbing_module

    def _narrow(repo_root: Path, *, agents_policy: object) -> object:
        transport = None
        del transport
        return object()

    @functools.wraps(_narrow)
    def _decorated(repo_root: Path, *, agents_policy: object) -> object:
        return _narrow(repo_root, agents_policy=agents_policy)

    for starter in (_narrow, _decorated, functools.partial(_narrow)):
        monkeypatch.setattr(
            commit_plumbing_module,
            "_resolve_commit_start_commit_bridge",
            lambda starter=starter: starter,
        )
        commit_plumbing_module._default_commit_bridge_factory(
            workspace_root=Path("/workspace"),
            drain="commit",
            agents_policy=None,
            transport=AgentTransport.CODEX,
        )
