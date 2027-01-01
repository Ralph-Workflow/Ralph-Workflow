from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

import pytest
from loguru import logger

from ralph.cli.commands import run as run_module
from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.mcp.upstream.tool_catalog_cache import cache_tool_catalog
from ralph.mcp.upstream.upstream_tool import UpstreamTool
from ralph.mcp.upstream.validation import UpstreamValidationReport
from ralph.pipeline import runner as runner_module
from ralph.project_policy import cli_integration
from ralph.workspace import WorkspaceScope

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path

    from ralph.mcp.upstream.config import UpstreamMcpServer
    from ralph.pipeline.factory import PipelineDeps


class Start(Protocol):
    def __call__(
        self,
        meanwhile: Callable[[], None] = ...,
        *,
        an_agent_works: bool = ...,
        exit_code: int = ...,
    ) -> int: ...


_ONE_SERVER = '[mcp_servers.first]\ntransport = "http"\nurl = "http://example.invalid/first"\n'
_ANOTHER_ADDRESS = _ONE_SERVER.replace("invalid/first", "invalid/moved")
_DEAD = "the server is dead"
_TOOLS = [UpstreamTool(name="look", description="", input_schema={})]


def _configure(root: Path, servers: str) -> None:
    (root / ".agent" / "mcp.toml").write_text(servers, encoding="utf-8")


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name, folder in (("HOME", "home"), ("XDG_CONFIG_HOME", "xdg"), ("XDG_CACHE_HOME", "cache")):
        monkeypatch.setenv(name, str(tmp_path / folder))
    root = tmp_path / "project"
    (root / ".agent").mkdir(parents=True)
    (root / "PROMPT.md").write_text("prompt", encoding="utf-8")
    _configure(root, _ONE_SERVER)
    return root


@pytest.fixture
def validations_of_a_start(project: Path, monkeypatch: pytest.MonkeyPatch) -> Start:
    asked: list[Path] = []

    def validate(workspace_root: Path) -> int:
        asked.append(workspace_root)
        cache_tool_catalog(workspace_root, {"first": _TOOLS})
        return int((project / _DEAD).exists())

    def runner(_config: object, _state: object, *, pipeline_deps: PipelineDeps) -> int:
        check = pipeline_deps.validate_custom_mcp_servers_fn or validate
        return check(project)

    for name, stand_in in (
        ("validate_custom_mcp_servers", validate),
        ("validate_required_inputs", lambda _scope: None),
        ("load_config", lambda *_args, **_kwargs: UnifiedConfig()),
        ("load_policy_for_workspace_scope", lambda *_args, **_kwargs: None),
        ("resolve_workspace_scope", lambda: WorkspaceScope(project)),
        ("sync_shipped_skills", lambda *_args, **_kwargs: None),
    ):
        monkeypatch.setattr(run_module, name, stand_in)
    monkeypatch.setattr(run_module.state, "run_func", runner)

    def start(
        meanwhile: Callable[[], None] = lambda: None,
        *,
        an_agent_works: bool = False,
        exit_code: int = 0,
    ) -> int:
        def readiness(*, on_agents_start: Callable[[], None], **_kwargs: object) -> int:
            if an_agent_works:
                on_agents_start()
            meanwhile()
            return 0

        monkeypatch.setattr(cli_integration, "run_project_policy_readiness", readiness)
        assert run_module.run_pipeline(display_context=make_display_context()) == exit_code
        return len(asked)

    return start


def test_unchanged_servers_are_validated_once(validations_of_a_start: Start) -> None:
    assert validations_of_a_start() == 1


def test_servers_are_validated_again_after_an_agent_worked(validations_of_a_start: Start) -> None:
    assert validations_of_a_start(an_agent_works=True) == 2


def test_a_server_that_died_while_an_agent_worked_is_noticed(
    validations_of_a_start: Start, project: Path
) -> None:
    died = (project / _DEAD).touch

    assert validations_of_a_start(died, an_agent_works=True, exit_code=1) == 2


@pytest.mark.parametrize(
    "servers", [_ANOTHER_ADDRESS, _ONE_SERVER + _ONE_SERVER.replace("first", "second")]
)
def test_servers_changed_since_the_first_validation_are_validated_again(
    validations_of_a_start: Start, project: Path, servers: str
) -> None:
    assert validations_of_a_start(lambda: _configure(project, servers)) == 2


def test_a_server_without_known_tools_is_validated_again(
    validations_of_a_start: Start, project: Path
) -> None:
    assert validations_of_a_start(lambda: cache_tool_catalog(project, {})) == 2


def test_a_project_without_servers_is_not_validated_again(
    validations_of_a_start: Start, project: Path
) -> None:
    _configure(project, "")

    assert validations_of_a_start() == 1


def test_the_check_is_announced_before_the_first_server_starts(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    said: list[str] = []
    said_before_the_check: list[str] = []

    def validate(servers: Iterable[UpstreamMcpServer], *, strict: bool) -> UpstreamValidationReport:
        del servers, strict
        said_before_the_check.extend(said)
        return UpstreamValidationReport(servers=())

    monkeypatch.setattr(runner_module, "VALIDATE_MCP", validate)
    sink = logger.add(lambda message: said.append(message.record["message"]), level="INFO")
    try:
        runner_module.validate_custom_mcp_servers(project)
    finally:
        logger.remove(sink)

    assert said_before_the_check == ["Checking 1 MCP server(s): asking each one for its tools."]
