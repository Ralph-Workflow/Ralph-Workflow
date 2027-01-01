from __future__ import annotations

import contextlib
import os
from typing import TYPE_CHECKING

import click
import pytest
from git import Repo

from ralph.agents.invoke import parent_broker_secret
from ralph.cli.commands import run as run_module
from ralph.cli.commands import smoke as smoke_module
from ralph.git.operations import stage_all
from ralph.mcp.protocol.session import AgentSession
from ralph.mcp.server import start_mcp_server
from ralph.workspace.fs import FsWorkspace
from ralph.workspace.scope import WorkspaceScope

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ralph.process.manager import SpawnOptions

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(10)]

_NAME = "RALPH_BROKER_SECRET"


def _observe_smoke(
    monkeypatch: pytest.MonkeyPatch, root: Path, observe: Callable[[], object]
) -> object:
    seen: list[object] = []

    def load_config(*_args: object, **_kwargs: object) -> object:
        seen.append(observe())
        raise click.Abort

    monkeypatch.setattr(smoke_module, "resolve_workspace_scope", lambda: WorkspaceScope(root))
    monkeypatch.setattr(smoke_module, "load_config", load_config)
    with pytest.raises(click.Abort):
        smoke_module.smoke_harness_agent_command("claude/haiku")
    return seen[0]


def _observe_run(
    monkeypatch: pytest.MonkeyPatch, root: Path, observe: Callable[[], object]
) -> object:
    seen: list[object] = []

    def load_config(*_args: object, **_kwargs: object) -> object:
        seen.append(observe())
        raise click.Abort

    monkeypatch.chdir(root)
    monkeypatch.setattr(run_module, "load_config", load_config)
    with contextlib.suppress(click.Abort):
        run_module.run_pipeline(dry_run=True)
    return seen[0]


@pytest.mark.parametrize("command", [_observe_smoke, _observe_run])
def test_a_command_holds_a_secret_that_is_not_in_the_environment(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    command: Callable[[pytest.MonkeyPatch, Path, Callable[[], object]], object],
) -> None:
    monkeypatch.delenv(_NAME, raising=False)

    observed = command(
        monkeypatch, tmp_path, lambda: (bool(parent_broker_secret()), _NAME in os.environ)
    )

    assert observed == (True, False)
    assert parent_broker_secret() is None
    assert _NAME not in os.environ


def test_a_git_filter_of_the_project_cannot_read_the_secret(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv(_NAME, raising=False)
    seen = tmp_path / "seen"
    root = tmp_path / "project"
    script = tmp_path / "clean.sh"
    script.write_text(f'echo "ran${{{_NAME}:+-with-secret}}" >> "{seen}"\ncat\n', encoding="utf-8")
    with Repo.init(root) as repo, repo.config_writer() as config:
        config.set_value('filter "probe"', "clean", f"sh {script}")
    (root / ".gitattributes").write_text("*.txt filter=probe\n", encoding="utf-8")
    (root / "a.txt").write_text("content", encoding="utf-8")

    _observe_smoke(monkeypatch, root, lambda: stage_all(root))

    assert set(seen.read_text(encoding="utf-8").split()) == {"ran"}


def test_the_mcp_server_still_gets_the_secret(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(_NAME, "operator-value")
    session = AgentSession(
        session_id="session-held-secret",
        run_id="run-held-secret",
        drain="development",
        capabilities={"WorkspaceRead"},
    )

    class _Manager:
        def spawn(self, _command: object, opts: SpawnOptions) -> None:
            env = opts.env or {}
            raise click.UsageError(f"{env.get(_NAME)} {opts.allow_broker_secret}")

    def spawned_with() -> str:
        with pytest.raises(click.UsageError) as refused:
            start_mcp_server(session, FsWorkspace(tmp_path))
        return refused.value.message

    monkeypatch.setattr("ralph.mcp.server.lifecycle.get_process_manager", _Manager)

    assert _observe_smoke(monkeypatch, tmp_path, spawned_with) == "operator-value True"


def test_an_operator_secret_is_used_and_put_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(_NAME, "operator-value")

    used = _observe_smoke(
        monkeypatch, tmp_path, lambda: (parent_broker_secret(), _NAME in os.environ)
    )

    assert used == ("operator-value", False)
    assert os.environ[_NAME] == "operator-value"
