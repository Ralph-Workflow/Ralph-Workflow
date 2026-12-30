from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from ralph.agents.invoke import (
    BuildCommandOptions,
    InvokeOptions,
    ResolvedInvocationRuntime,
    UnsupportedMcpTransportError,
    build_command,
    resolve_invocation_runtime,
)
from ralph.config.enums import AgentTransport
from ralph.config.models import AgentConfig
from ralph.mcp.protocol.env import MCP_ENDPOINT_ENV

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path


class FakeUpstream:
    def __init__(self, name: str = "fake-upstream") -> None:
        self.name = name
        self.env = {f"{name.upper()}_VAR": "test-value"}


def _make_fake_apply_upstream_env() -> Callable[..., None]:
    def fake_apply_upstream_env(
        upstreams: list[Any],
        workspace_path: object,
        runtime_env: dict[str, str],
        server_env: dict[str, str],
    ) -> None:
        server_env.clear()
        for upstream in upstreams:
            if hasattr(upstream, "env"):
                server_env.update(upstream.env)

    return fake_apply_upstream_env


def _assert_no_endpoint_no_extra_env(transport: AgentTransport, tmp_path: Path) -> None:
    config = AgentConfig(cmd="test-agent", transport=transport)

    result = resolve_invocation_runtime(
        config,
        extra_env=None,
        workspace_path=tmp_path,
        _base_env={},
    )

    assert isinstance(result, ResolvedInvocationRuntime)
    if transport in {AgentTransport.CLAUDE, AgentTransport.CLAUDE_INTERACTIVE}:
        assert isinstance(result.agent_env, dict)
        assert result.agent_env["CLAUDE_CODE_FORK_SUBAGENT"] == "1"
    else:
        assert result.agent_env is None
    assert result.server_env is None
    assert result.mcp_endpoint is None


def _assert_no_endpoint_with_base_env(transport: AgentTransport, tmp_path: Path) -> None:
    base_env: Mapping[str, str] = {"PATH": "/usr/bin", "HOME": "/home/test"}
    config = AgentConfig(cmd="test-agent", transport=transport)

    result = resolve_invocation_runtime(
        config,
        extra_env={},
        workspace_path=tmp_path,
        _base_env=base_env,
    )

    assert isinstance(result, ResolvedInvocationRuntime)
    assert result.mcp_endpoint is None


def _assert_configurable_command_builder_parity(
    transport: AgentTransport,
    cmd: str,
    session_flag: str | None,
    yolo_flag: str | None,
    verbose_flag: str | None,
    print_flag: str | None,
    expected_argv: list[str],
    tmp_path: Path,
) -> None:
    prompt_file = tmp_path / "PROMPT.md"
    prompt_file.write_text("hello world", encoding="utf-8")

    config = AgentConfig(
        cmd=cmd,
        session_flag=session_flag,
        yolo_flag=yolo_flag,
        verbose_flag=verbose_flag,
        print_flag=print_flag,
        transport=transport,
    )

    model_flag = "--model gpt-4"
    if transport == AgentTransport.OPENCODE:
        model_flag = "--model opencode/some-model"
    elif transport == AgentTransport.AGY:
        model_flag = "--model claude-3"
    elif transport == AgentTransport.NANOCODER:
        model_flag = "--provider openai --model gpt-4"

    options = BuildCommandOptions(
        session_id="sess-123",
        verbose=True,
        model_flag=model_flag,
        workspace_path=tmp_path,
    )

    expected = [str(tmp_path) if x == "WORKSPACE_PATH_PLACEHOLDER" else x for x in expected_argv]

    res = build_command(config, str(prompt_file), options=options)
    assert res == expected


class TestResolveInvocationRuntimeParity:
    @pytest.mark.parametrize("has_endpoint", [False, True])
    def test_opencode_resolver_parity(
        self,
        has_endpoint: bool,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        extra_env: dict[str, str] = {}
        endpoint = "http://localhost:8080" if has_endpoint else None
        if has_endpoint:
            extra_env[MCP_ENDPOINT_ENV] = endpoint

        config = AgentConfig(cmd="test-agent", transport=AgentTransport.OPENCODE)

        fake_provider_config = "fake-opencode-provider-config"
        fake_upstream = FakeUpstream("test-upstream")

        def fake_build_opencode_provider_config(
            opencode_config: str | None,
            ep: str,
            *,
            unsafe_mode: bool = False,
            workspace_path: Path | None = None,
        ) -> tuple[str, list[FakeUpstream]]:
            return fake_provider_config, [fake_upstream]

        monkeypatch.setattr(
            "ralph.agents.invoke.build_opencode_provider_config",
            fake_build_opencode_provider_config,
        )
        with InvokeOptions.upstream_env_applier_override(_make_fake_apply_upstream_env()):
            result = resolve_invocation_runtime(
                config,
                extra_env=extra_env,
                workspace_path=tmp_path,
                _base_env={},
            )

        assert isinstance(result, ResolvedInvocationRuntime)
        if has_endpoint:
            assert isinstance(result.agent_env, dict)
            assert "OPENCODE_CONFIG_CONTENT" in result.agent_env
            assert result.agent_env["OPENCODE_CONFIG_CONTENT"] == fake_provider_config
            assert isinstance(result.server_env, dict)
            assert result.mcp_endpoint == endpoint
        else:
            assert result.agent_env is None
            assert result.server_env is None
            assert result.mcp_endpoint is None

    @pytest.mark.parametrize("has_endpoint", [False, True])
    def test_agy_resolver_parity(
        self,
        has_endpoint: bool,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        extra_env: dict[str, str] = {}
        endpoint = "http://localhost:8080" if has_endpoint else None
        if has_endpoint:
            extra_env[MCP_ENDPOINT_ENV] = endpoint

        config = AgentConfig(cmd="test-agent", transport=AgentTransport.AGY)
        fake_upstream = FakeUpstream("test-upstream")

        def fake_load_existing_agy_upstream_servers(
            workspace_path: object,
        ) -> list[FakeUpstream]:
            return [fake_upstream]

        monkeypatch.setattr(
            "ralph.agents.invoke.load_existing_agy_upstream_servers",
            fake_load_existing_agy_upstream_servers,
        )
        with InvokeOptions.upstream_env_applier_override(_make_fake_apply_upstream_env()):
            result = resolve_invocation_runtime(
                config,
                extra_env=extra_env,
                workspace_path=tmp_path,
                _base_env={},
            )

        assert isinstance(result, ResolvedInvocationRuntime)
        if has_endpoint:
            assert isinstance(result.agent_env, dict)
            assert isinstance(result.server_env, dict)
            assert result.server_env["TEST-UPSTREAM_VAR"] == "test-value"
            assert result.mcp_endpoint == endpoint
        else:
            assert result.agent_env is None
            assert result.server_env is None
            assert result.mcp_endpoint is None

    @pytest.mark.parametrize("has_endpoint", [False, True])
    def test_nanocoder_resolver_parity(
        self,
        has_endpoint: bool,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        extra_env: dict[str, str] = {}
        if has_endpoint:
            extra_env[MCP_ENDPOINT_ENV] = "http://localhost:8080"
        config = AgentConfig(cmd="test-agent", transport=AgentTransport.NANOCODER)

        fake_mcp_config = "fake-nanocoder-mcp-config"
        fake_upstream = FakeUpstream("test-upstream")

        def fake_build_nanocoder_mcp_config(
            nanocoder_mcp_servers: str | None,
            ep: str,
            *,
            always_allow: tuple[str, ...] = (),
            unsafe_mode: bool = False,
            workspace_path: object = None,
            env: Mapping[str, str] | None = None,
        ) -> tuple[str, list[FakeUpstream]]:
            return fake_mcp_config, [fake_upstream]

        def fake_load_existing_nanocoder_upstream_servers(
            workspace_path: object,
            *,
            env: Mapping[str, str] | None = None,
        ) -> list[FakeUpstream]:
            return [fake_upstream]

        monkeypatch.setattr(
            "ralph.agents.invoke.build_nanocoder_mcp_config",
            fake_build_nanocoder_mcp_config,
        )
        monkeypatch.setattr(
            "ralph.agents.invoke.load_existing_nanocoder_upstream_servers",
            fake_load_existing_nanocoder_upstream_servers,
        )
        with InvokeOptions.upstream_env_applier_override(_make_fake_apply_upstream_env()):
            result = resolve_invocation_runtime(
                config,
                extra_env=extra_env,
                workspace_path=tmp_path,
                _base_env={},
            )

        assert isinstance(result, ResolvedInvocationRuntime)
        if has_endpoint:
            assert isinstance(result.agent_env, dict)
            assert "NANOCODER_MCPSERVERS" in result.agent_env
            assert result.agent_env["NANOCODER_MCPSERVERS"] == fake_mcp_config
            assert isinstance(result.server_env, dict)
            assert result.mcp_endpoint == "http://localhost:8080"
        else:
            assert result.agent_env is None
            assert result.server_env is None
            assert result.mcp_endpoint is None

    @pytest.mark.parametrize("has_endpoint", [False, True])
    def test_codex_resolver_parity(
        self,
        has_endpoint: bool,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        extra_env: dict[str, str] = {}
        if has_endpoint:
            extra_env[MCP_ENDPOINT_ENV] = "http://localhost:8080"

        config = AgentConfig(cmd="test-agent", transport=AgentTransport.CODEX)

        fake_codex_home = "/fake/codex/home"
        fake_upstream = FakeUpstream("test-upstream")

        def fake_prepare_codex_home_with_upstreams(
            ep: str | None,
            *,
            workspace_path: object = None,
            existing_home: str | None = None,
            master_prompt_file: str | None = None,
            unsafe_mode: bool = False,
        ) -> tuple[str, list[FakeUpstream]]:
            return fake_codex_home, [fake_upstream]

        monkeypatch.setattr(
            "ralph.agents.invoke.prepare_codex_home_with_upstreams",
            fake_prepare_codex_home_with_upstreams,
        )
        with InvokeOptions.upstream_env_applier_override(_make_fake_apply_upstream_env()):
            result = resolve_invocation_runtime(
                config,
                extra_env=extra_env,
                workspace_path=tmp_path,
                _base_env={},
            )

        assert isinstance(result, ResolvedInvocationRuntime)
        if has_endpoint:
            assert isinstance(result.agent_env, dict)
            assert "CODEX_HOME" in result.agent_env
            assert result.agent_env["CODEX_HOME"] == fake_codex_home
            assert isinstance(result.server_env, dict)
            assert result.mcp_endpoint == "http://localhost:8080"
        else:
            assert result.agent_env is None
            assert result.server_env is None
            assert result.mcp_endpoint is None

    @pytest.mark.parametrize(
        "transport", [AgentTransport.CLAUDE, AgentTransport.CLAUDE_INTERACTIVE]
    )
    @pytest.mark.parametrize("has_endpoint", [False, True])
    def test_claude_resolver_parity(
        self,
        transport: AgentTransport,
        has_endpoint: bool,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        extra_env: dict[str, str] = {}
        endpoint = "http://localhost:8080" if has_endpoint else None
        if has_endpoint:
            extra_env[MCP_ENDPOINT_ENV] = endpoint

        config = AgentConfig(cmd="test-agent", transport=transport)
        fake_upstream = FakeUpstream("test-upstream")

        def fake_load_existing_claude_upstream_servers(
            workspace_path: object,
        ) -> list[FakeUpstream]:
            return [fake_upstream]

        monkeypatch.setattr(
            "ralph.agents.invoke.load_existing_claude_upstream_servers",
            fake_load_existing_claude_upstream_servers,
        )
        with InvokeOptions.upstream_env_applier_override(_make_fake_apply_upstream_env()):
            result = resolve_invocation_runtime(
                config,
                extra_env=extra_env,
                workspace_path=tmp_path,
                _base_env={},
            )

        assert isinstance(result, ResolvedInvocationRuntime)
        assert isinstance(result.agent_env, dict)
        assert result.agent_env["CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH"] == "3"
        assert result.agent_env["CLAUDE_CODE_FORK_SUBAGENT"] == "1"
        assert result.agent_env["CLAUDE_CODE_DISABLE_EXPLORE_PLAN_AGENTS"] == "0"
        assert result.agent_env["CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS"] == "0"
        if has_endpoint:
            assert isinstance(result.server_env, dict)
            assert result.mcp_endpoint == endpoint
        else:
            assert result.server_env is None
            assert result.mcp_endpoint is None

    def test_claude_resolver_preserves_or_repairs_subagent_depth(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:

        for base_depth, extra_depth, expected_depth in [
            ("8", None, "8"),
            ("8", "12", "12"),
            ("8", "0", "3"),
            ("8", "invalid", "3"),
            (None, None, "3"),
        ]:
            base_env = (
                {"CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH": base_depth}
                if base_depth is not None
                else {}
            )
            extra_env = (
                {"CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH": extra_depth}
                if extra_depth is not None
                else {}
            )
            monkeypatch.setattr(
                "ralph.agents.invoke.load_existing_claude_upstream_servers",
                lambda _workspace_path: [],
            )

            result = resolve_invocation_runtime(
                AgentConfig(cmd="test-agent", transport=AgentTransport.CLAUDE),
                extra_env=extra_env,
                workspace_path=tmp_path,
                _base_env=base_env,
            )

            assert result.agent_env is not None
            assert result.agent_env["CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH"] == expected_depth

    def test_generic_resolver_parity(self, tmp_path: Path) -> None:
        config = AgentConfig(cmd="test-agent", transport=AgentTransport.GENERIC)

        result = resolve_invocation_runtime(
            config,
            extra_env={},
            workspace_path=tmp_path,
            _base_env={},
        )

        assert isinstance(result, ResolvedInvocationRuntime)
        assert result.agent_env is None
        assert result.server_env is None
        assert result.mcp_endpoint is None

    def test_generic_with_endpoint_raises(self, tmp_path: Path) -> None:
        extra_env: dict[str, str] = {str(MCP_ENDPOINT_ENV): "http://localhost:8080"}
        config = AgentConfig(cmd="test-agent", transport=AgentTransport.GENERIC)

        with pytest.raises(UnsupportedMcpTransportError):
            resolve_invocation_runtime(
                config,
                extra_env=extra_env,
                workspace_path=tmp_path,
                _base_env={},
            )

    def test_no_endpoint_no_extra_env(self, tmp_path: Path) -> None:

        for transport in [
            AgentTransport.OPENCODE,
            AgentTransport.NANOCODER,
            AgentTransport.CODEX,
            AgentTransport.CLAUDE,
            AgentTransport.CLAUDE_INTERACTIVE,
            AgentTransport.GENERIC,
        ]:
            _assert_no_endpoint_no_extra_env(transport, tmp_path)

    @pytest.mark.parametrize("transport", [AgentTransport.AGY], ids=["agy"])
    def test_no_endpoint_no_extra_env_agy(
        self,
        transport: AgentTransport,
        tmp_path: Path,
    ) -> None:
        _assert_no_endpoint_no_extra_env(transport, tmp_path)

    def test_no_endpoint_with_base_env(self, tmp_path: Path) -> None:

        for transport in [
            AgentTransport.OPENCODE,
            AgentTransport.NANOCODER,
            AgentTransport.CODEX,
            AgentTransport.CLAUDE,
            AgentTransport.CLAUDE_INTERACTIVE,
            AgentTransport.GENERIC,
        ]:
            _assert_no_endpoint_with_base_env(transport, tmp_path)

    @pytest.mark.parametrize("transport", [AgentTransport.AGY], ids=["agy"])
    def test_no_endpoint_with_base_env_agy(
        self,
        transport: AgentTransport,
        tmp_path: Path,
    ) -> None:
        _assert_no_endpoint_with_base_env(transport, tmp_path)

    def test_configurable_command_builder_parity(self, tmp_path: Path) -> None:

        for transport, cmd, session_flag, yolo_flag, verbose_flag, print_flag, expected_argv in [
            (
                AgentTransport.OPENCODE,
                "opencode",
                "--session {}",
                "--skip-stuff",
                "--verbose",
                None,
                [
                    "opencode",
                    "run",
                    "--format",
                    "json",
                    "--session",
                    "sess-123",
                    "--skip-stuff",
                    "--verbose",
                    "--model",
                    "opencode/some-model",
                    "--print-logs",
                    "--log-level",
                    "ERROR",
                    "This session was reopened in a new process. Any background subagents it "
                    "started earlier ended with the old process unless their results are already "
                    "in this conversation: do not wait for them, and start again only the ones "
                    "you still need.\n\nhello world",
                ],
            ),
            (
                AgentTransport.NANOCODER,
                "nanocoder",
                None,
                None,
                None,
                None,
                [
                    "nanocoder",
                    "--mode",
                    "yolo",
                    "--provider",
                    "openai",
                    "--model",
                    "gpt-4",
                    "--no-plain",
                    "run",
                    "hello world",
                ],
            ),
            (
                AgentTransport.CODEX,
                "codex exec",
                None,
                "--bypass",
                None,
                None,
                [
                    "codex",
                    "exec",
                    "--json",
                    "--bypass",
                    "--model",
                    "gpt-4",
                    "hello world",
                ],
            ),
        ]:
            _assert_configurable_command_builder_parity(
                transport,
                cmd,
                session_flag,
                yolo_flag,
                verbose_flag,
                print_flag,
                expected_argv,
                tmp_path,
            )

    @pytest.mark.parametrize(
        (
            "transport",
            "cmd",
            "session_flag",
            "yolo_flag",
            "verbose_flag",
            "print_flag",
            "expected_argv",
        ),
        [
            pytest.param(
                AgentTransport.AGY,
                "agy",
                "--session {}",
                "--skip-perms",
                "--verbose",
                "--print",
                [
                    "agy",
                    "--output-format",
                    "stream-json",
                    "--skip-perms",
                    "--session",
                    "sess-123",
                    "--add-dir",
                    "WORKSPACE_PATH_PLACEHOLDER",
                    "--verbose",
                    "--model",
                    "claude-3",
                    "--print-timeout",
                    "2h",
                    "--print",
                    "hello world",
                ],
                id="agy-agy---session {}---skip-perms---verbose---print-expected_argv3",
            ),
        ],
    )
    def test_configurable_command_builder_parity_agy(
        self,
        transport: AgentTransport,
        cmd: str,
        session_flag: str | None,
        yolo_flag: str | None,
        verbose_flag: str | None,
        print_flag: str | None,
        expected_argv: list[str],
        tmp_path: Path,
    ) -> None:
        _assert_configurable_command_builder_parity(
            transport,
            cmd,
            session_flag,
            yolo_flag,
            verbose_flag,
            print_flag,
            expected_argv,
            tmp_path,
        )
