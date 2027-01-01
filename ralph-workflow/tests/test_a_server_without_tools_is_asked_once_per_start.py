from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.cli.commands import run as run_module
from ralph.cli.commands.run import RunPipelineRequest
from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.mcp.upstream import client as client_module
from ralph.mcp.upstream.tool_catalog_cache import get_tool_catalog
from ralph.mcp.upstream.upstream_tool import UpstreamTool
from ralph.mcp.upstream.validation import UpstreamServerReport, UpstreamValidationReport
from ralph.pipeline import runner as runner_module
from ralph.pipeline.state import PipelineState
from ralph.project_policy import cli_integration
from ralph.workspace import WorkspaceScope

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from pathlib import Path

    from ralph.mcp.upstream.config import UpstreamMcpServer
    from ralph.pipeline.factory import PipelineDeps

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(30)]

_SERVERS = "".join(
    f'[mcp_servers.{name}]\ntransport = "http"\nurl = "http://example.invalid/{name}"\n'
    for name in ("useful", "empty")
)


class _Servers:
    def __init__(self) -> None:
        self.tools = {"useful": ["look"], "empty": list[str]()}
        self.checks = 0
        self.seen_by_the_run: list[dict[str, list[str]]] = []

    def validate(
        self, servers: Iterable[UpstreamMcpServer], *, strict: bool
    ) -> UpstreamValidationReport:
        del strict
        self.checks += 1
        return UpstreamValidationReport(
            servers=tuple(
                UpstreamServerReport(
                    name=server.name,
                    transport=server.transport,
                    ok=True,
                    tool_count=len(self.tools[server.name]),
                    error=None,
                )
                for server in servers
            )
        )


class _Client:
    def __init__(self, tools: list[str]) -> None:
        self._tools = tools

    def list_tools(self) -> list[UpstreamTool]:
        return [UpstreamTool(name=name, description="", input_schema={}) for name in self._tools]


@pytest.fixture
def servers(tmp_git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Servers:
    for name, folder in (("HOME", "home"), ("XDG_CONFIG_HOME", "xdg"), ("XDG_CACHE_HOME", "cache")):
        monkeypatch.setenv(name, str(tmp_path / folder))
    (tmp_git_repo / ".agent").mkdir()
    (tmp_git_repo / ".agent" / "mcp.toml").write_text(_SERVERS, encoding="utf-8")
    (tmp_git_repo / "PROMPT.md").write_text("prompt", encoding="utf-8")
    servers = _Servers()

    def run_the_pipeline(_config: object, _state: object, *, pipeline_deps: PipelineDeps) -> int:
        check = (
            pipeline_deps.validate_custom_mcp_servers_fn
            or runner_module.validate_custom_mcp_servers
        )
        code = check(tmp_git_repo)
        servers.seen_by_the_run.append(
            {
                name: [tool.name for tool in tools]
                for name, tools in get_tool_catalog(tmp_git_repo).items()
            }
        )
        return code

    for module, name, stand_in in (
        (runner_module, "VALIDATE_MCP", servers.validate),
        (runner_module, "PROBE_AGENT_TRANSPORTS", lambda *_args, **_kwargs: ()),
        (client_module, "make_upstream_client", lambda server: _Client(servers.tools[server.name])),
        (cli_integration, "run_project_policy_readiness", lambda **_kwargs: 0),
        (run_module, "load_resume_state", lambda _scope: PipelineState(phase="development")),
        (run_module, "validate_required_inputs", lambda _scope: None),
        (run_module, "load_config", lambda *_args, **_kwargs: UnifiedConfig()),
        (run_module, "load_policy_for_workspace_scope", lambda *_args, **_kwargs: None),
        (run_module, "resolve_workspace_scope", lambda: WorkspaceScope(tmp_git_repo)),
        (run_module, "sync_shipped_skills", lambda *_args, **_kwargs: None),
        (run_module.state, "run_func", run_the_pipeline),
    ):
        monkeypatch.setattr(module, name, stand_in)
    return servers


@pytest.fixture
def warned() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(message.record["message"]), level="WARNING")
    yield lines
    logger.remove(sink)


def _start(*, resume: bool) -> None:
    request = RunPipelineRequest(resume=resume)
    assert run_module.run_pipeline(request, display_context=make_display_context()) == 0


@pytest.mark.parametrize("resume", [False, True])
def test_a_whole_start_asks_every_server_once_and_names_the_one_without_tools(
    servers: _Servers, warned: list[str], resume: bool
) -> None:
    _start(resume=resume)

    assert servers.checks == 1
    (line,) = [line for line in warned if "offers no tools" in line]
    assert "'empty'" in line


@pytest.mark.parametrize("resume", [False, True])
def test_tools_a_server_offers_later_reach_the_next_start(
    servers: _Servers, warned: list[str], resume: bool
) -> None:
    _start(resume=False)
    warned.clear()
    servers.tools["empty"] = ["search"]

    _start(resume=resume)

    assert servers.checks == 2
    assert servers.seen_by_the_run == [
        {"useful": ["look"], "empty": []},
        {"useful": ["look"], "empty": ["search"]},
    ]
    assert not [line for line in warned if "offers no tools" in line]


def test_a_damaged_list_of_tools_is_not_taken_for_an_empty_one(
    tmp_path: Path, servers: _Servers
) -> None:
    del servers
    catalog = tmp_path / "other" / ".agent" / "mcp" / "parent_catalog.json"
    catalog.parent.mkdir(parents=True)
    catalog.write_text('{"empty": [], "damaged": [1]}', encoding="utf-8")

    assert get_tool_catalog(tmp_path / "other") == {"empty": []}
