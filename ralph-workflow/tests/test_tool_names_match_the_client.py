from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import partial
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

import ralph.cli.commands.commit as commit_cli
from ralph.agents.invoke import QuotaExhaustedError
from ralph.agents.registry import AgentRegistry
from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import AgentTransport
from ralph.config.general_config import GeneralConfig
from ralph.config.models import AgentConfig, UnifiedConfig
from ralph.display.context import make_display_context
from ralph.language_detector.models import ProjectStack
from ralph.mcp.artifacts.format_docs import materialize_all_format_docs
from ralph.mcp.artifacts.markdown import Diagnostic
from ralph.mcp.multimodal.capabilities import UNKNOWN_IDENTITY
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.server import JsonRpcRequest, McpServer, McpServerError
from ralph.mcp.server.runtime import ServerState
from ralph.mcp.session_plan import build_session_mcp_plan
from ralph.mcp.tools.bridge import build_ralph_tool_registry
from ralph.mcp.tools.client_tool_names import (
    TOOL_NAME_PREFIX_ENV,
    TOOL_NAME_PREFIX_PLACEHOLDER,
    name_tools_for_transport,
    tool_name_prefix_for_transport,
)
from ralph.mcp.tools.exec import ExecutionError
from ralph.mcp.tools.names import RalphToolName
from ralph.mcp.tools.workspace import handle_read_media
from ralph.phases.required_artifacts import (
    build_retry_hint,
    build_validation_retry_hint,
    retry_hint_path,
    validation_corrective_action,
)
from ralph.pipeline.conflict_resolution.graph import PHASE_RESOLUTION
from ralph.pipeline.conflict_resolution.prompt import render_conflict_prompt
from ralph.pipeline.effect_executor import execute_agent_effect
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.pipeline.plumbing.commit_plumbing import run_commit_plumbing
from ralph.pipeline.session_bridge import build_session_bridge
from ralph.policy.loader import load_policy
from ralph.policy.models import AgentsPolicy
from ralph.project_policy import analysis, remediation
from ralph.prompts.master_prompt import build_master_prompt
from ralph.prompts.materialize import (
    PromptPhaseContext,
    PromptPhaseOptions,
    materialize_prompt_for_phase,
)
from ralph.prompts.types import SessionCapabilities, SessionDrain
from ralph.workspace.fs import FsWorkspace
from ralph.workspace.memory import MemoryWorkspace
from ralph.workspace.scope import WorkspaceScope
from tests._pipeline_deps_factory import make_test_pipeline_deps
from tests._session_fake_mcp_bridge import _FakeMcpBridge

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from ralph.mcp.server.lifecycle import McpServerExtras

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_names_are_translated_from_any_client_to_the_connected_one": (
        "a name in the form Cursor uses is translated too"
    ),
    "test_every_client_has_an_expected_prefix": (
        "cursor-agent builds a name from the server name, a hyphen and the listed name; the long name is no longer listed"
    ),
}


_BARE = ""
_DOUBLE_UNDERSCORE = "mcp__ralph__"
_SERVER_AND_HYPHEN = "ralph-"
_CLIENT_PREFIXES: dict[AgentTransport, str] = {
    AgentTransport.CLAUDE: _DOUBLE_UNDERSCORE,
    AgentTransport.CLAUDE_INTERACTIVE: _DOUBLE_UNDERSCORE,
    AgentTransport.CODEX: _DOUBLE_UNDERSCORE,
    AgentTransport.CURSOR: _SERVER_AND_HYPHEN,
    AgentTransport.KIMI: _DOUBLE_UNDERSCORE,
    AgentTransport.OPENCODE: "ralph_",
    AgentTransport.AGY: _BARE,
    AgentTransport.PI: _BARE,
    AgentTransport.NANOCODER: _BARE,
    AgentTransport.GENERIC: _BARE,
}
_QUOTED = "read_file returns mcp__ralph__exec and ralph_submit_md_artifact"
_ONE_CLIENT_PER_PREFIX = tuple(
    {prefix: transport for transport, prefix in _CLIENT_PREFIXES.items()}.values()
)
_PREFIX_ALTERNATIVES = "|".join(
    sorted(re.escape(prefix) for prefix in set(_CLIENT_PREFIXES.values()) - {_BARE})
)
_ALTERNATIVES = "|".join(
    sorted((re.escape(tool.value) for tool in RalphToolName), key=len, reverse=True)
)
_MENTION = re.compile(
    rf"(?<![\w./-])(?P<prefix>{_PREFIX_ALTERNATIVES})?(?P<name>{_ALTERNATIVES})(?![\w/-]|\.\w)"
)
_PHASES = (
    ("planning", SessionDrain.PLANNING),
    ("planning_analysis", SessionDrain.PLANNING),
    ("development", SessionDrain.DEVELOPMENT),
    ("development_analysis", SessionDrain.DEVELOPMENT_ANALYSIS),
)


def _wrong_names(text: str, transport: AgentTransport) -> list[str]:
    wrong: list[str] = []
    for mention in _MENTION.finditer(text):
        ordinary_word = "_" not in mention["name"] and mention["prefix"] is None
        quoted = text[mention.start() - 1 : mention.start()] == "`" == text[mention.end() :][:1]
        if ordinary_word and not quoted:
            continue
        if (mention["prefix"] or "") != _CLIENT_PREFIXES[transport]:
            wrong.append(text[max(0, mention.start() - 30) : mention.end() + 10])
    return wrong


def _assert_named_for(text: str, transport: AgentTransport) -> None:
    assert _MENTION.search(text), "the text names no tool, so it proves nothing"
    assert _wrong_names(text, transport) == []


def test_every_client_has_an_expected_prefix() -> None:
    assert set(_CLIENT_PREFIXES) == set(AgentTransport)
    assert {
        transport: tool_name_prefix_for_transport(transport) for transport in AgentTransport
    } == _CLIENT_PREFIXES


@pytest.mark.parametrize("transport", AgentTransport)
def test_names_are_translated_from_any_client_to_the_connected_one(
    transport: AgentTransport,
) -> None:
    prefix = _CLIENT_PREFIXES[transport]
    source = (
        "ralph_submit_md_artifact, ralph_ralph_submit_md_artifact, "
        "mcp__ralph__declare_complete, ralph-read_file; `exec` may exec .agent/exec_wait/log"
    )

    named = name_tools_for_transport(source, transport)

    assert named == (
        f"{prefix}ralph_submit_md_artifact, {prefix}ralph_submit_md_artifact, "
        f"{prefix}declare_complete, {prefix}read_file; `{prefix}exec` may exec .agent/exec_wait/log"
    )
    assert name_tools_for_transport(named, transport) == named


@pytest.mark.parametrize("transport", _ONE_CLIENT_PER_PREFIX)
@pytest.mark.parametrize(("phase", "drain"), _PHASES)
def test_phase_prompts_name_tools_as_the_client_does(
    tmp_path: Path, transport: AgentTransport, phase: str, drain: SessionDrain
) -> None:
    workspace = MemoryWorkspace(root=str(tmp_path))
    workspace.write("PROMPT.md", "Build the thing")
    workspace.write(".agent/PLAN.md", "Do the work")
    workspace.write(
        retry_hint_path(phase), build_retry_hint(phase, _QUOTED, unsubmitted_draft=True)
    )
    policy = load_policy(tmp_path / ".agent")

    path = materialize_prompt_for_phase(
        PromptPhaseContext(
            phase=phase,
            workspace=workspace,
            pipeline_policy=policy.pipeline,
            session_caps=SessionCapabilities.defaults_for_drain(
                drain, tool_name_prefix=tool_name_prefix_for_transport(transport)
            ),
            workspace_root=tmp_path,
        ),
        PromptPhaseOptions(artifacts_policy=policy.artifacts),
    )

    prompt = workspace.read(path)
    assert (_QUOTED in prompt) == (phase != "planning")
    _assert_named_for(prompt.replace(_QUOTED, ""), transport)


@pytest.mark.parametrize("planning_style", [True, False])
@pytest.mark.parametrize("transport", AgentTransport)
def test_master_prompt_names_tools_as_the_client_does(
    transport: AgentTransport, planning_style: bool
) -> None:
    text = build_master_prompt(
        planning_style=planning_style,
        master_prompt_path="master.md",
        product_criteria_path="PROMPT.md",
        transport=transport,
    )

    _assert_named_for(text, transport)


@pytest.mark.parametrize("transport", _ONE_CLIENT_PER_PREFIX)
def test_artifact_format_files_name_tools_as_the_client_does(
    tmp_path: Path, transport: AgentTransport
) -> None:
    paths = materialize_all_format_docs(
        tmp_path, tool_name_prefix=tool_name_prefix_for_transport(transport)
    )

    _assert_named_for("\n".join((tmp_path / path).read_text("utf-8") for path in paths), transport)


@dataclass
class _PromptRecorder:
    seen: list[str] = field(default_factory=list)

    def __call__(
        self, config: AgentConfig, prompt_file: str, *, options: object | None = None
    ) -> Iterator[str]:
        del config, options
        self.seen.append(Path(prompt_file).read_text("utf-8"))
        return iter(("done",))


def _policy_prompt(root: Path, phase: str) -> str:
    workspace = MemoryWorkspace(root=str(root))
    workspace.write(
        retry_hint_path(phase), build_retry_hint(phase, _QUOTED, unsubmitted_draft=True)
    )
    seen: list[str] = []

    def record(
        *, phase: str, prompt_path: str, progress_check: Callable[[], bool] | None = None
    ) -> bool:
        del phase, progress_check
        seen.append(workspace.read(prompt_path))
        return False

    if phase == analysis.PHASE_ANALYSIS:
        analysis.run_analysis_phase(workspace, ProjectStack(), invoke_agent=record)
    else:
        remediation.run_remediation_phase(workspace, ProjectStack(), [], invoke_agent=record)
    return seen[0]


def _conflict_prompt(root: Path, phase: str) -> str:
    hint = root / retry_hint_path(phase)
    hint.parent.mkdir(parents=True, exist_ok=True)
    hint.write_text(
        build_validation_retry_hint(
            "development_result",
            [Diagnostic(rule_id="MD001", severity="error", line=1, section="", message=_QUOTED)],
        ),
        encoding="utf-8",
    )
    path = render_conflict_prompt(
        root=root,
        target="main",
        conflicted_paths=("a.py",),
        round_index=1,
        round_cap=3,
        surviving_marker_paths=(),
        replaying_commit_sha="abc",
        replaying_commit_subject=_QUOTED,
        strategy_history=(_QUOTED,),
    )
    assert path is not None
    return path.read_text("utf-8")


def _prompt_seen_by(root: Path, transport: AgentTransport, phase: str, prompt_file: Path) -> str:
    config = AgentConfig(cmd="agent", transport=transport)
    recorder = _PromptRecorder()
    display_context = make_display_context()

    class _Registry:
        def get(self, name: str) -> AgentConfig:
            del name
            return config

    execute_agent_effect(
        InvokeAgentEffect(agent_name="agent", phase=phase, prompt_file=str(prompt_file)),
        UnifiedConfig(),
        make_test_pipeline_deps(
            display_context=display_context,
            bridge=_FakeMcpBridge(),
            registry_factory=lambda _config: _Registry(),
        ),
        WorkspaceScope(root),
        display_context=display_context,
        invoke_agent=recorder,
        attempt_finalizer=None,
    )
    return recorder.seen[0]


_COMMIT_CHAIN = (AgentTransport.AGY, AgentTransport.CODEX, AgentTransport.OPENCODE)


@pytest.fixture(scope="module")
def _telemetry_loaded() -> None:
    import_module("ralph.telemetry")


@pytest.mark.usefixtures("_telemetry_loaded")
@pytest.mark.parametrize(
    ("phase", "render"),
    [
        (analysis.PHASE_ANALYSIS, _policy_prompt),
        (remediation.PHASE_REMEDIATION, _policy_prompt),
        (PHASE_RESOLUTION, _conflict_prompt),
    ],
)
def test_each_agent_of_a_chain_reads_the_shared_prompt_with_its_own_names(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
    render: Callable[[Path, str], str],
) -> None:
    monkeypatch.setattr(
        "ralph.pipeline.conflict_resolution.sight.classify_conflict_kinds",
        lambda _root, _paths, entries=None: {},
    )
    prompt_file = tmp_path / "shared_prompt.md"
    prompt_file.write_text(render(tmp_path, phase), encoding="utf-8")

    for transport in _ONE_CLIENT_PER_PREFIX:
        prompt = _prompt_seen_by(tmp_path, transport, phase, prompt_file)
        assert TOOL_NAME_PREFIX_PLACEHOLDER not in prompt
        assert prompt.count(_QUOTED) == (3 if phase == PHASE_RESOLUTION else 1)
        _assert_named_for(prompt.replace(_QUOTED, ""), transport)


@pytest.mark.usefixtures("_telemetry_loaded")
@pytest.mark.parametrize("client_without_server", [None, *_COMMIT_CHAIN])
def test_each_agent_of_a_commit_chain_gets_its_own_names(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    client_without_server: AgentTransport | None,
) -> None:
    configs = {
        transport.value: AgentConfig(cmd=transport.value, transport=transport)
        for transport in _COMMIT_CHAIN
    }
    display_context = make_display_context()
    events: list[str] = []
    server_prefix: list[str] = []

    class _Bridge(_FakeMcpBridge):
        run_id = "commit-run"

        def start(self) -> None:
            events.append("opened")

        def shutdown(self) -> None:
            events.append("closed")

    def start_server(
        session: object, workspace: object, extras: McpServerExtras | None = None
    ) -> _Bridge:
        del session, workspace
        assert extras is not None
        prefix = (extras.extra_env or {}).get(TOOL_NAME_PREFIX_ENV, "")
        if client_without_server is not None and prefix == _CLIENT_PREFIXES[client_without_server]:
            raise McpServerError("port is taken", restart_count=0)
        server_prefix.append(prefix)
        return _Bridge()

    def refusing_agent(config: AgentConfig, _prompt_file: str, *, options: object) -> Iterator[str]:
        del options
        assert config.transport is not None
        format_file = tmp_path / ".agent/artifact-formats/commit_message.md"
        _assert_named_for(format_file.read_text("utf-8"), config.transport)
        assert server_prefix[-1] == _CLIENT_PREFIXES[config.transport]
        events.append(config.cmd)
        raise QuotaExhaustedError(config.cmd, "429 Too Many Requests", returncode=1)

    def no_probe(_config: UnifiedConfig, *, trusted_parent: Path | None = None) -> None:
        del trusted_parent

    monkeypatch.setattr(commit_cli, "invoke_agent", refusing_agent)
    monkeypatch.setattr(
        "ralph.recovery.dead_agent_probe.production_dead_agent_probe_runner", no_probe
    )
    result = run_commit_plumbing(
        diff="diff --git a/a.py b/a.py\n+x = 1\n",
        repo_root=tmp_path,
        chain_config=commit_cli.CommitChainConfig(
            registry=AgentRegistry.from_config(UnifiedConfig(agents=configs)),
            agents=list(configs),
            verbose=False,
            agents_policy=AgentsPolicy(),
            general_config=UnifiedConfig(general=GeneralConfig(max_same_agent_retries=0)),
        ),
        display_context=display_context,
        pipeline_deps=make_test_pipeline_deps(
            display_context,
            bridge_factory=partial(build_session_bridge, start_mcp_server_fn=start_server),
            recovery_clock=FakeClock(start=0.0),
        ),
    )

    assert events == [
        step
        for transport in _COMMIT_CHAIN
        if transport is not client_without_server
        for step in ("opened", transport.value, "closed")
    ]
    not_started = [detail.split(";")[0] for detail in result.failure_details if "port is" in detail]
    assert not_started == [
        f"Ralph's tool server did not start for commit agent '{transport.value}', "
        "so the agent was not run: port is taken"
        for transport in _COMMIT_CHAIN
        if transport is client_without_server
    ]


@pytest.mark.parametrize("transport", AgentTransport)
def test_the_server_is_told_how_its_client_names_tools(
    tmp_path: Path, transport: AgentTransport
) -> None:
    plan = build_session_mcp_plan(
        drain="development",
        workspace_path=tmp_path,
        transport=transport,
        agents_policy=load_policy(tmp_path / ".agent").agents,
    )

    assert (plan.server_env or {}).get(TOOL_NAME_PREFIX_ENV, "") == _CLIENT_PREFIXES[transport]


@pytest.mark.parametrize("transport", _ONE_CLIENT_PER_PREFIX)
def test_tool_descriptions_name_tools_as_the_client_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, transport: AgentTransport
) -> None:
    monkeypatch.setenv(TOOL_NAME_PREFIX_ENV, _CLIENT_PREFIXES[transport])
    policy = SessionCapabilities.defaults_for_drain(SessionDrain.DEVELOPMENT)
    session = AgentSession(
        session_id="s",
        run_id="r",
        drain="development",
        capabilities={capability.value for capability in policy.capabilities.to_vec()},
        model_identity=UNKNOWN_IDENTITY,
    )
    workspace = MemoryWorkspace(root=str(tmp_path))
    server = McpServer(
        session=session,
        workspace=workspace,
        registry=build_ralph_tool_registry(session, workspace),
    )
    texts: list[str] = []

    def collect(value: object) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if key == "description" and isinstance(item, str):
                    texts.append(item)
                else:
                    collect(item)
        elif isinstance(value, list):
            for item in value:
                collect(item)

    response, _ = server.handle_request(
        JsonRpcRequest(jsonrpc="2.0", method="tools/list", params={}, msg_id=1), ServerState.RUNNING
    )
    collect(json.loads(json.dumps(response.result)))

    _assert_named_for("\n".join(texts), transport)


@pytest.mark.parametrize("transport", _ONE_CLIENT_PER_PREFIX)
@pytest.mark.parametrize("job_id", [None, "job-1"])
def test_command_timeout_advice_names_tools_as_the_client_does(
    monkeypatch: pytest.MonkeyPatch, transport: AgentTransport, job_id: str | None
) -> None:
    monkeypatch.setenv(TOOL_NAME_PREFIX_ENV, _CLIENT_PREFIXES[transport])

    causes = ("stalled", "no_progress", "abandoned", "inactivity", "hard_cap")
    text = "\n".join(
        str(ExecutionError("late", timed_out=True, timeout_ms=1, timeout_cause=c, job_id=job_id))
        for c in causes
    )

    _assert_named_for(text, transport)


@pytest.mark.parametrize("transport", _ONE_CLIENT_PER_PREFIX)
def test_corrective_action_names_tools_as_the_client_does(transport: AgentTransport) -> None:
    text = validation_corrective_action(
        "commit_message", [], tool_name_prefix=_CLIENT_PREFIXES[transport]
    )

    _assert_named_for(text, transport)


@pytest.mark.parametrize("transport", _ONE_CLIENT_PER_PREFIX)
@pytest.mark.parametrize(
    "params",
    [{"path": "shot.png", "format": "metadata"}, {"path": "ralph://media/unknown/handle"}],
)
def test_media_advice_names_tools_as_the_client_does(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    transport: AgentTransport,
    params: dict[str, object],
) -> None:
    monkeypatch.setenv(TOOL_NAME_PREFIX_ENV, _CLIENT_PREFIXES[transport])
    (tmp_path / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    session = AgentSession(
        session_id="s",
        run_id="r",
        drain="development",
        capabilities={"media.read"},
        model_identity=UNKNOWN_IDENTITY,
    )

    result = handle_read_media(session, FsWorkspace(tmp_path), params)

    _assert_named_for(result.content[0].text, transport)
