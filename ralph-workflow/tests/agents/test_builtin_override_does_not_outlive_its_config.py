from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.agents.catalog import default_catalog
from ralph.agents.parsers import list_parser_keys, resolve_parser_key
from ralph.agents.registry import AgentRegistry
from ralph.config.enums import AgentTransport, JsonParserType
from ralph.config.models import AgentConfig, UnifiedConfig

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.timeout_seconds(5)


def _headless(cmd: str) -> AgentConfig:
    return AgentConfig(
        cmd=cmd,
        output_flag="--output-format=stream-json",
        json_parser=JsonParserType.CLAUDE,
        transport=AgentTransport.CLAUDE,
    )


def _catalog_command(name: str) -> str | None:
    support = default_catalog().get(name)
    return support.config.cmd if support is not None else None


def _parser_key_of_stock_command() -> str:
    return resolve_parser_key("claude -p", JsonParserType.CLAUDE, AgentTransport.CLAUDE)


@pytest.fixture(autouse=True)
def _stock_agents() -> Iterator[None]:
    AgentRegistry.from_config(UnifiedConfig())
    yield
    AgentRegistry.from_config(UnifiedConfig())


def test_an_overridden_builtin_adds_no_parser_key() -> None:
    before = list_parser_keys()

    AgentRegistry().register("claude-headless", _headless("wrapped-claude -p"))

    assert list_parser_keys() == before


@pytest.mark.parametrize("cmd", ["wrapped-claude -p", "claude -p", "codex exec"])
def test_a_config_without_the_override_gets_the_builtin_back(cmd: str) -> None:
    key_before = _parser_key_of_stock_command()
    AgentRegistry.from_config(UnifiedConfig(agents={"claude-headless": _headless(cmd)}))
    assert _catalog_command("claude-headless") == cmd

    AgentRegistry.from_config(UnifiedConfig())

    assert _catalog_command("claude-headless") == "claude -p"
    assert _parser_key_of_stock_command() == key_before
    codex = default_catalog().get("codex exec")
    by_command = default_catalog().get("claude -p")
    assert codex is not None
    assert codex.name == "codex"
    assert by_command is not None
    assert by_command.name == "claude-headless"


def test_a_config_used_again_gets_its_override_back() -> None:
    config = UnifiedConfig(agents={"claude-headless": _headless("wrapped-claude -p")})
    AgentRegistry.from_config(config)
    AgentRegistry.from_config(UnifiedConfig())

    AgentRegistry.from_config(config)

    assert _catalog_command("claude-headless") == "wrapped-claude -p"
    assert _catalog_command("claude-headless/haiku") == "wrapped-claude -p"
