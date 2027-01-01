from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast, runtime_checkable

from loguru import logger

from ralph.agents.agy_auth_vault import (
    AGY_CONFIG_RELATIVE_DIR,
    agy_auth_vault_dir,
    project_agy_auth,
    write_back_agy_auth,
)
from ralph.agents.invoke._errors import UnsupportedMcpTransportError
from ralph.agents.invoke._invoke_options import (
    _PLATFORM_OVERRIDE,
    _UPSTREAM_ENV_APPLIER_OVERRIDE,
)
from ralph.agents.invoke._resolved_invocation_runtime import ResolvedInvocationRuntime
from ralph.agents.invoke._runtime_resolvers._agy_skills import project_agy_skill_roots
from ralph.agents.invoke._runtime_resolvers._cursor_login import (
    CursorLogin,
    choose_cursor_login,
    ide_login,
    keychain_login,
    payload_has_token,
)
from ralph.config.enums import AgentTransport
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed
from ralph.mcp.protocol.env import MCP_ENDPOINT_ENV, MCP_RUN_ID_ENV
from ralph.mcp.protocol.startup import (
    PreflightError,
    ensure_no_preflight_error,
    extract_preflight_tool_names,
    initialize_request,
    initialized_notification,
    parse_http_endpoint,
    post_http_jsonrpc_with_session,
    tools_list_request,
)
from ralph.mcp.tool_contract import canonicalize_tool_names
from ralph.mcp.transport.codex import release_codex_home
from ralph.mcp.transport.common import merge_existing_upstreams
from ralph.mcp.transport.cursor import _mirror_cursor_home
from ralph.mcp.transport.pi import PI_MCP_EXTENSION_ENV, write_pi_mcp_extension
from ralph.mcp.transport.private_config_root import prepare_private_config_root
from ralph.timeout_defaults import OPENCODE_OUTPUT_TOKEN_CAP

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ralph.config.models import AgentConfig
    from ralph.mcp.upstream.config import UpstreamMcpServer


_OPENCODE_OUTPUT_CAP_ENV = "OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX"
_RUST_TOOLCHAIN_HOME_DIRECTORIES = (("RUSTUP_HOME", ".rustup"), ("CARGO_HOME", ".cargo"))


def _redirect_home(
    runtime_env: dict[str, str],
    base_env: Mapping[str, str],
    source_home: Path,
    private_home: Path,
) -> None:
    for variable, directory in _RUST_TOOLCHAIN_HOME_DIRECTORIES:
        toolchain_home = source_home / directory
        if (
            variable not in runtime_env
            and base_env.get(variable) is None
            and DEFAULT_FILE_BACKEND.exists(toolchain_home)
        ):
            runtime_env[variable] = str(toolchain_home)
    runtime_env["HOME"] = str(private_home)


@runtime_checkable
class _InvokeCompatibilitySeam(Protocol):
    def _apply_upstream_env(
        self,
        upstreams: tuple[UpstreamMcpServer, ...],
        workspace_path: Path | None,
        runtime_env: dict[str, str],
        server_env: dict[str, str],
    ) -> None: ...

    def discover_http_mcp_tool_names(self, endpoint: str) -> list[str]: ...

    def build_opencode_provider_config(
        self,
        existing: str | None,
        endpoint: str,
        *,
        unsafe_mode: bool = False,
        workspace_path: Path | None = None,
    ) -> tuple[str, tuple[UpstreamMcpServer, ...]]: ...

    def build_nanocoder_mcp_config(
        self,
        existing: str | None,
        endpoint: str,
        *,
        always_allow: tuple[str, ...] = (),
        unsafe_mode: bool = False,
        workspace_path: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> tuple[str, tuple[UpstreamMcpServer, ...]]: ...

    def load_existing_nanocoder_upstream_servers(
        self, workspace_path: Path | None, *, env: dict[str, str] | None = None
    ) -> tuple[UpstreamMcpServer, ...]: ...

    def prepare_codex_home_with_upstreams(
        self,
        endpoint: str | None,
        *,
        workspace_path: Path | None,
        existing_home: str | None,
        master_prompt_file: str | None,
        unsafe_mode: bool = False,
        run_id: str | None = None,
    ) -> tuple[str, tuple[UpstreamMcpServer, ...]]: ...

    def load_existing_claude_upstream_servers(
        self, workspace_path: Path | None = None
    ) -> tuple[UpstreamMcpServer, ...]: ...

    def load_existing_agy_upstream_servers(
        self, workspace_path: Path | None = None
    ) -> tuple[UpstreamMcpServer, ...]: ...

    def load_existing_cursor_upstream_servers(
        self, workspace_path: Path | None = None
    ) -> tuple[UpstreamMcpServer, ...]: ...

    def load_existing_kimi_upstream_servers(
        self, workspace_path: Path | None = None
    ) -> tuple[UpstreamMcpServer, ...]: ...


@runtime_checkable
class _InvokeModule(Protocol):
    def _apply_upstream_env(
        self,
        upstreams: tuple[object, ...],
        workspace_path: Path | None,
        runtime_env: dict[str, str],
        server_env: dict[str, str],
    ) -> None: ...

    def discover_http_mcp_tool_names(self, endpoint: str) -> list[str]: ...

    def build_opencode_provider_config(
        self,
        existing: str | None,
        endpoint: str,
        *,
        unsafe_mode: bool = False,
        workspace_path: Path | None = None,
    ) -> tuple[str, tuple[object, ...]]: ...

    def build_nanocoder_mcp_config(
        self,
        existing: str | None,
        endpoint: str,
        *,
        always_allow: tuple[str, ...] = (),
        unsafe_mode: bool = False,
        workspace_path: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> tuple[str, tuple[object, ...]]: ...

    def load_existing_nanocoder_upstream_servers(
        self, workspace_path: Path | None, *, env: dict[str, str] | None = None
    ) -> tuple[object, ...]: ...

    def prepare_codex_home_with_upstreams(
        self,
        endpoint: str | None,
        *,
        workspace_path: Path | None,
        existing_home: str | None,
        master_prompt_file: str | None,
        unsafe_mode: bool = False,
        run_id: str | None = None,
    ) -> tuple[str, tuple[object, ...]]: ...

    def load_existing_claude_upstream_servers(
        self, workspace_path: Path | None = None
    ) -> tuple[object, ...]: ...

    def load_existing_agy_upstream_servers(
        self, workspace_path: Path | None = None
    ) -> tuple[object, ...]: ...

    def load_existing_cursor_upstream_servers(
        self, workspace_path: Path | None = None
    ) -> tuple[object, ...]: ...

    def load_existing_kimi_upstream_servers(
        self, workspace_path: Path | None = None
    ) -> tuple[object, ...]: ...


@runtime_checkable
class RuntimeResolver(Protocol):
    def resolve(
        self,
        config: AgentConfig,
        extra_env: dict[str, str] | None,
        workspace_path: Path | None,
        *,
        base_env: Mapping[str, str] | None = None,
        master_prompt_file: str | None = None,
        unsafe_mode: bool = False,
    ) -> ResolvedInvocationRuntime: ...


def _invoke_module() -> _InvokeCompatibilitySeam:
    return cast("_InvokeCompatibilitySeam", sys.modules["ralph.agents.invoke"])


def _apply_upstream_env(
    upstreams: tuple[UpstreamMcpServer, ...],
    workspace_path: Path | None,
    runtime_env: dict[str, str],
    server_env: dict[str, str],
) -> None:
    override = _UPSTREAM_ENV_APPLIER_OVERRIDE.get()
    if override is not None:
        override(upstreams, workspace_path, runtime_env, server_env)
        return
    _invoke_module()._apply_upstream_env(upstreams, workspace_path, runtime_env, server_env)


def _current_platform() -> str:
    override = _PLATFORM_OVERRIDE.get()
    if override is not None:
        return override
    return sys.platform


def _canonical_http_mcp_tool_names(endpoint: str) -> tuple[str, ...]:
    try:
        visible_tool_names = _invoke_module().discover_http_mcp_tool_names(endpoint)
    except (PreflightError, ValueError) as exc:
        logger.warning("Failed to discover Ralph MCP tools for provider allowlist: {}", exc)
        return ()
    return canonicalize_tool_names(visible_tool_names)


def _discover_http_mcp_tool_names(endpoint: str) -> list[str]:
    target = parse_http_endpoint(endpoint)
    initialize_response, session_id = post_http_jsonrpc_with_session(
        endpoint,
        target,
        initialize_request(),
    )
    ensure_no_preflight_error("HTTP MCP initialize", initialize_response.get("error"))
    initialized_response, session_id = post_http_jsonrpc_with_session(
        endpoint,
        target,
        initialized_notification(),
        session_id=session_id,
    )
    ensure_no_preflight_error(
        "HTTP MCP notifications/initialized", initialized_response.get("error")
    )
    tools_response, _ = post_http_jsonrpc_with_session(
        endpoint,
        target,
        tools_list_request(),
        session_id=session_id,
    )
    ensure_no_preflight_error("HTTP MCP tools/list", tools_response.get("error"))
    return extract_preflight_tool_names(tools_response.get("result"), "HTTP MCP")


def _get_endpoint(runtime_env: dict[str, str], base_env: Mapping[str, str]) -> str | None:
    return runtime_env.get(MCP_ENDPOINT_ENV) or base_env.get(MCP_ENDPOINT_ENV)


_CURSOR_SSH_MARKERS = ("SSH_CLIENT", "SSH_TTY", "SSH_CONNECTION")


def _read_valid_cursor_auth(source: Path) -> dict[str, object] | None:
    try:
        payload: object = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    credential_payload = cast("dict[str, object]", payload)
    return credential_payload if payload_has_token(credential_payload) else None


def _is_valid_cursor_auth_file(source: Path) -> bool:
    return _read_valid_cursor_auth(source) is not None


def _replace_private_cursor_auth(destination: Path, payload: dict[str, object]) -> None:
    destination.unlink(missing_ok=True)
    write_text_if_changed(
        DEFAULT_FILE_BACKEND,
        destination,
        json.dumps(payload, separators=(",", ":")),
        encoding="utf-8",
        prepare_write=lambda: destination.parent.mkdir(parents=True, exist_ok=True),
    )


def _cursor_ide_state_db(source_home: Path, source_config_home: Path) -> Path:
    if _current_platform() == "darwin":
        return source_home / "Library/Application Support/Cursor/User/globalStorage/state.vscdb"
    return source_config_home / "Cursor/User/globalStorage/state.vscdb"


def _cursor_login_candidates(source_home: Path, source_config_home: Path) -> list[CursorLogin]:
    candidates = [
        CursorLogin(f"auth.json at {source_auth}", payload)
        for source_auth in (
            source_config_home / "cursor" / "auth.json",
            source_home / ".cursor" / "auth.json",
        )
        if (payload := _read_valid_cursor_auth(source_auth)) is not None
    ]
    if _current_platform() == "darwin" and (keychain := keychain_login(source_home)):
        candidates.append(keychain)
    if ide := ide_login(_cursor_ide_state_db(source_home, source_config_home)):
        candidates.append(ide)
    return candidates


class OpencodeRuntimeResolver:
    def resolve(
        self,
        config: AgentConfig,
        extra_env: dict[str, str] | None,
        workspace_path: Path | None,
        *,
        base_env: Mapping[str, str] | None = None,
        master_prompt_file: str | None = None,
        unsafe_mode: bool = False,
    ) -> ResolvedInvocationRuntime:

        _env = base_env if base_env is not None else cast("Mapping[str, str]", os.environ)
        runtime_env = dict(extra_env or {})
        server_env: dict[str, str] = {}
        endpoint = _get_endpoint(runtime_env, _env)

        if not endpoint:
            return ResolvedInvocationRuntime(agent_env=runtime_env or None)

        if endpoint is None:
            raise RuntimeError("endpoint must be set for OPENCODE transport")

        opencode_config = runtime_env.get("OPENCODE_CONFIG_CONTENT") or _env.get(
            "OPENCODE_CONFIG_CONTENT"
        )
        provider_config, upstreams = _invoke_module().build_opencode_provider_config(
            opencode_config,
            endpoint,
            unsafe_mode=unsafe_mode,
            workspace_path=workspace_path,
        )
        runtime_env["OPENCODE_CONFIG_CONTENT"] = provider_config
        if _OPENCODE_OUTPUT_CAP_ENV not in runtime_env and _OPENCODE_OUTPUT_CAP_ENV not in _env:
            runtime_env[_OPENCODE_OUTPUT_CAP_ENV] = str(OPENCODE_OUTPUT_TOKEN_CAP)

        _apply_upstream_env(upstreams, workspace_path, runtime_env, server_env)

        return ResolvedInvocationRuntime(
            agent_env=runtime_env or None,
            server_env=server_env or None,
            mcp_endpoint=endpoint,
        )


class NanocoderRuntimeResolver:
    def resolve(
        self,
        config: AgentConfig,
        extra_env: dict[str, str] | None,
        workspace_path: Path | None,
        *,
        base_env: Mapping[str, str] | None = None,
        master_prompt_file: str | None = None,
        unsafe_mode: bool = False,
    ) -> ResolvedInvocationRuntime:

        _env = base_env if base_env is not None else cast("Mapping[str, str]", os.environ)
        runtime_env = dict(extra_env or {})
        server_env: dict[str, str] = {}
        endpoint = _get_endpoint(runtime_env, _env)

        if not endpoint:
            return ResolvedInvocationRuntime(agent_env=runtime_env or None)

        runtime_env.setdefault("NANOCODER_TRUST_DIRECTORY", "1")
        nanocoder_mcp_servers = runtime_env.get("NANOCODER_MCPSERVERS") or _env.get(
            "NANOCODER_MCPSERVERS"
        )

        mcp_config, env_upstreams = _invoke_module().build_nanocoder_mcp_config(
            nanocoder_mcp_servers,
            endpoint,
            always_allow=_canonical_http_mcp_tool_names(endpoint),
            unsafe_mode=unsafe_mode,
            workspace_path=workspace_path,
            env=runtime_env or dict(_env),
        )
        runtime_env["NANOCODER_MCPSERVERS"] = mcp_config

        _apply_upstream_env(
            _invoke_module().load_existing_nanocoder_upstream_servers(
                workspace_path,
                env=runtime_env or dict(_env),
            )
            + env_upstreams,
            workspace_path,
            runtime_env,
            server_env,
        )

        return ResolvedInvocationRuntime(
            agent_env=runtime_env or None,
            server_env=server_env or None,
            mcp_endpoint=endpoint,
        )


class CodexRuntimeResolver:
    def resolve(
        self,
        config: AgentConfig,
        extra_env: dict[str, str] | None,
        workspace_path: Path | None,
        *,
        base_env: Mapping[str, str] | None = None,
        master_prompt_file: str | None = None,
        unsafe_mode: bool = False,
    ) -> ResolvedInvocationRuntime:

        _env = base_env if base_env is not None else cast("Mapping[str, str]", os.environ)
        runtime_env = dict(extra_env or {})
        server_env: dict[str, str] = {}
        endpoint = _get_endpoint(runtime_env, _env)

        if not endpoint and master_prompt_file is None:
            return ResolvedInvocationRuntime(agent_env=runtime_env or None)

        run_id = runtime_env.get(str(MCP_RUN_ID_ENV))
        if run_id is None:
            codex_home, upstreams = _invoke_module().prepare_codex_home_with_upstreams(
                endpoint,
                workspace_path=workspace_path,
                existing_home=runtime_env.get("CODEX_HOME") or _env.get("CODEX_HOME"),
                master_prompt_file=master_prompt_file,
                unsafe_mode=unsafe_mode,
            )
        else:
            codex_home, upstreams = _invoke_module().prepare_codex_home_with_upstreams(
                endpoint,
                workspace_path=workspace_path,
                existing_home=runtime_env.get("CODEX_HOME") or _env.get("CODEX_HOME"),
                master_prompt_file=master_prompt_file,
                unsafe_mode=unsafe_mode,
                run_id=run_id,
            )
        runtime_env["CODEX_HOME"] = codex_home

        _apply_upstream_env(upstreams, workspace_path, runtime_env, server_env)

        def _release() -> None:
            release_codex_home(codex_home)
            shutil.rmtree(codex_home, ignore_errors=True)

        return ResolvedInvocationRuntime(
            agent_env=runtime_env or None,
            server_env=server_env or None,
            mcp_endpoint=endpoint,
            cleanup=_release,
            codex_home=Path(codex_home),
        )


class ClaudeRuntimeResolver:
    def resolve(
        self,
        config: AgentConfig,
        extra_env: dict[str, str] | None,
        workspace_path: Path | None,
        *,
        base_env: Mapping[str, str] | None = None,
        master_prompt_file: str | None = None,
        unsafe_mode: bool = False,
    ) -> ResolvedInvocationRuntime:

        _env = base_env if base_env is not None else cast("Mapping[str, str]", os.environ)
        runtime_env = dict(extra_env or {})
        configured_depth = runtime_env.get("CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH") or _env.get(
            "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH", "3"
        )
        try:
            preserved_depth = max(3, int(configured_depth))
        except ValueError:
            preserved_depth = 3
        runtime_env.update(
            {
                "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH": str(preserved_depth),
                "CLAUDE_CODE_FORK_SUBAGENT": "1",
                "CLAUDE_CODE_DISABLE_EXPLORE_PLAN_AGENTS": "0",
                "CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS": "0",
            }
        )
        server_env: dict[str, str] = {}
        endpoint = _get_endpoint(runtime_env, _env)

        if not endpoint:
            return ResolvedInvocationRuntime(agent_env=runtime_env)

        _apply_upstream_env(
            _invoke_module().load_existing_claude_upstream_servers(workspace_path),
            workspace_path,
            runtime_env,
            server_env,
        )

        return ResolvedInvocationRuntime(
            agent_env=runtime_env or None,
            server_env=server_env or None,
            mcp_endpoint=endpoint,
        )


class AgyRuntimeResolver:
    def resolve(
        self,
        config: AgentConfig,
        extra_env: dict[str, str] | None,
        workspace_path: Path | None,
        *,
        base_env: Mapping[str, str] | None = None,
        master_prompt_file: str | None = None,
        unsafe_mode: bool = False,
    ) -> ResolvedInvocationRuntime:

        _env = base_env if base_env is not None else cast("Mapping[str, str]", os.environ)
        source_home = Path(_env.get("HOME", str(Path.home()))).expanduser()
        runtime_env = dict(extra_env or {})
        server_env: dict[str, str] = {}
        endpoint = _get_endpoint(runtime_env, _env)

        if not endpoint:
            return ResolvedInvocationRuntime(agent_env=runtime_env or None)

        resolved_workspace = workspace_path or Path.cwd()
        upstreams = _invoke_module().load_existing_agy_upstream_servers(resolved_workspace)
        _apply_upstream_env(upstreams, resolved_workspace, runtime_env, server_env)
        current_config: dict[str, object] = {
            "mcpServers": {"ralph": {"serverUrl": endpoint}},
            "workspace_path": resolved_workspace,
        }
        payload = json.dumps(
            merge_existing_upstreams(
                "agy", current_config, unsafe_mode=unsafe_mode, workspace_path=resolved_workspace
            ),
            indent=2,
        ).encode("utf-8")
        private_home, cleanup = prepare_private_config_root(
            (
                (Path(".gemini/antigravity-cli/mcp_config.json"), payload),
                (Path(".gemini/config/mcp_config.json"), payload),
            ),
            prefix="ralph-agy-home-",
        )
        auth_vault = agy_auth_vault_dir(_env)
        project_agy_auth(
            source_home / AGY_CONFIG_RELATIVE_DIR,
            private_home / AGY_CONFIG_RELATIVE_DIR,
            auth_vault,
        )
        release_private_home = cleanup

        def cleanup_with_write_back() -> None:
            write_back_agy_auth(private_home / AGY_CONFIG_RELATIVE_DIR, auth_vault)
            release_private_home()

        project_agy_skill_roots(source_home, private_home)
        _redirect_home(runtime_env, _env, source_home, private_home)

        return ResolvedInvocationRuntime(
            agent_env=runtime_env or None,
            server_env=server_env or None,
            mcp_endpoint=endpoint,
            cleanup=cleanup_with_write_back,
        )


class DefaultRuntimeResolver:
    def resolve(
        self,
        config: AgentConfig,
        extra_env: dict[str, str] | None,
        workspace_path: Path | None,
        *,
        base_env: Mapping[str, str] | None = None,
        master_prompt_file: str | None = None,
        unsafe_mode: bool = False,
    ) -> ResolvedInvocationRuntime:
        _env = base_env if base_env is not None else cast("Mapping[str, str]", os.environ)
        runtime_env = dict(extra_env or {})
        endpoint = _get_endpoint(runtime_env, _env)

        if endpoint is not None:
            msg = "Agent transport 'generic' does not declare how to receive Ralph MCP wiring"
            raise UnsupportedMcpTransportError(msg)

        return ResolvedInvocationRuntime(
            agent_env=runtime_env or None,
            server_env=None,
            mcp_endpoint=None,
        )


class PiRuntimeResolver:
    def resolve(
        self,
        config: AgentConfig,
        extra_env: dict[str, str] | None,
        workspace_path: Path | None,
        *,
        base_env: Mapping[str, str] | None = None,
        master_prompt_file: str | None = None,
        unsafe_mode: bool = False,
    ) -> ResolvedInvocationRuntime:
        _env = base_env if base_env is not None else cast("Mapping[str, str]", os.environ)
        runtime_env = dict(extra_env or {})
        endpoint = _get_endpoint(runtime_env, _env)
        runtime_env.pop(MCP_ENDPOINT_ENV, None)

        if not endpoint:
            return ResolvedInvocationRuntime(agent_env=runtime_env or None)

        extension_path, cleanup = write_pi_mcp_extension(endpoint, workspace_path=workspace_path)
        runtime_env[PI_MCP_EXTENSION_ENV] = str(extension_path)

        return ResolvedInvocationRuntime(
            agent_env=runtime_env or None,
            server_env=None,
            mcp_endpoint=endpoint,
            cleanup=cleanup,
        )


class CursorRuntimeResolver:
    def resolve(
        self,
        config: AgentConfig,
        extra_env: dict[str, str] | None,
        workspace_path: Path | None,
        *,
        base_env: Mapping[str, str] | None = None,
        master_prompt_file: str | None = None,
        unsafe_mode: bool = False,
    ) -> ResolvedInvocationRuntime:
        _env = base_env if base_env is not None else cast("Mapping[str, str]", os.environ)
        source_home = Path(_env.get("HOME", str(Path.home()))).expanduser()
        source_config_home = Path(
            _env.get("XDG_CONFIG_HOME") or source_home / ".config"
        ).expanduser()
        runtime_env = dict(extra_env or {})
        credential_store = runtime_env.get(
            "AGENT_CLI_CREDENTIAL_STORE", _env.get("AGENT_CLI_CREDENTIAL_STORE", "file")
        )
        runtime_env["AGENT_CLI_CREDENTIAL_STORE"] = (
            "memory" if credential_store == "memory" else "file"
        )
        cursor_api_key = _env.get("CURSOR_API_KEY")
        if cursor_api_key is not None and "CURSOR_API_KEY" not in runtime_env:
            runtime_env["CURSOR_API_KEY"] = cursor_api_key
        server_env: dict[str, str] = {}
        endpoint = _get_endpoint(runtime_env, _env)
        config_files: tuple[tuple[Path, bytes], ...] = ()

        if endpoint:
            resolved_workspace = workspace_path or Path.cwd()
            upstreams = _invoke_module().load_existing_cursor_upstream_servers(resolved_workspace)
            _apply_upstream_env(upstreams, resolved_workspace, runtime_env, server_env)
            current_config: dict[str, object] = {
                "mcpServers": {"ralph": {"url": endpoint}},
                "workspace_path": resolved_workspace,
            }
            config_payload = json.dumps(
                merge_existing_upstreams(
                    "cursor",
                    current_config,
                    unsafe_mode=unsafe_mode,
                    workspace_path=resolved_workspace,
                ),
                indent=2,
            ).encode("utf-8")
            config_files = ((Path(".cursor/mcp.json"), config_payload),)

        private_home, cleanup = prepare_private_config_root(
            config_files, prefix="ralph-cursor-home-"
        )
        _mirror_cursor_home(source_home / ".cursor", private_home / ".cursor")
        private_config_home = private_home / "config"
        login_choice = choose_cursor_login(
            _cursor_login_candidates(source_home, source_config_home)
        )
        for expired_login in login_choice.expired:
            logger.warning(
                "Cursor credentials: not using the {} login, it expired at {}",
                expired_login.source,
                expired_login.expires_at,
            )
        for private_auth in (
            private_home / ".cursor" / "auth.json",
            private_config_home / "cursor" / "auth.json",
        ):
            if login_choice.chosen is not None:
                _replace_private_cursor_auth(private_auth, login_choice.chosen.payload)
            else:
                private_auth.unlink(missing_ok=True)
        _redirect_home(runtime_env, _env, source_home, private_home)
        runtime_env["XDG_CONFIG_HOME"] = str(private_config_home)
        for marker in _CURSOR_SSH_MARKERS:
            runtime_env.pop(marker, None)

        return ResolvedInvocationRuntime(
            agent_env=runtime_env or None,
            server_env=server_env or None,
            mcp_endpoint=endpoint,
            cleanup=cleanup,
            credential_refusal=(
                login_choice.refusal_detail() if login_choice.chosen is None else None
            ),
        )


class KimiRuntimeResolver:
    def resolve(
        self,
        config: AgentConfig,
        extra_env: dict[str, str] | None,
        workspace_path: Path | None,
        *,
        base_env: Mapping[str, str] | None = None,
        master_prompt_file: str | None = None,
        unsafe_mode: bool = False,
    ) -> ResolvedInvocationRuntime:
        _env = base_env if base_env is not None else cast("Mapping[str, str]", os.environ)
        runtime_env = dict(extra_env or {})
        server_env: dict[str, str] = {}
        endpoint = _get_endpoint(runtime_env, _env)

        if not endpoint:
            return ResolvedInvocationRuntime(agent_env=runtime_env or None)

        resolved_workspace = workspace_path or Path.cwd()
        upstreams = _invoke_module().load_existing_kimi_upstream_servers(resolved_workspace)
        _apply_upstream_env(upstreams, resolved_workspace, runtime_env, server_env)
        current_config: dict[str, object] = {
            "mcpServers": {"ralph": {"url": endpoint}},
            "workspace_path": resolved_workspace,
        }
        payload = json.dumps(
            merge_existing_upstreams(
                "kimi", current_config, unsafe_mode=unsafe_mode, workspace_path=resolved_workspace
            ),
            indent=2,
        ).encode("utf-8")
        private_home, cleanup = prepare_private_config_root(
            ((Path("mcp.json"), payload),), prefix="ralph-kimi-home-"
        )
        runtime_env["KIMI_CODE_HOME"] = str(private_home)

        return ResolvedInvocationRuntime(
            agent_env=runtime_env or None,
            server_env=server_env or None,
            mcp_endpoint=endpoint,
            cleanup=cleanup,
        )


RUNTIME_RESOLVERS: dict[AgentTransport, type[RuntimeResolver]] = {
    AgentTransport.OPENCODE: OpencodeRuntimeResolver,
    AgentTransport.NANOCODER: NanocoderRuntimeResolver,
    AgentTransport.CODEX: CodexRuntimeResolver,
    AgentTransport.CLAUDE: ClaudeRuntimeResolver,
    AgentTransport.CLAUDE_INTERACTIVE: ClaudeRuntimeResolver,
    AgentTransport.AGY: AgyRuntimeResolver,
    AgentTransport.PI: PiRuntimeResolver,
    AgentTransport.CURSOR: CursorRuntimeResolver,
    AgentTransport.KIMI: KimiRuntimeResolver,
    AgentTransport.GENERIC: DefaultRuntimeResolver,
}

__all__ = [
    "RUNTIME_RESOLVERS",
    "AgyRuntimeResolver",
    "ClaudeRuntimeResolver",
    "CodexRuntimeResolver",
    "CursorRuntimeResolver",
    "DefaultRuntimeResolver",
    "KimiRuntimeResolver",
    "NanocoderRuntimeResolver",
    "OpencodeRuntimeResolver",
    "PiRuntimeResolver",
    "RuntimeResolver",
]
