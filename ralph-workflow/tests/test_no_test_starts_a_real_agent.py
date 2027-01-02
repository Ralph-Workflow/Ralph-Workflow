from __future__ import annotations

import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ralph.agents.registry import builtin_agents
from ralph.process import get_process_manager
from ralph.process.manager import PtySpawnOptions, SpawnOptions
from tests._agent_start_guard import prepare_agent_start_guard, take_refused_agent_start

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(10)]

_SCRIPT = '#!/bin/sh\necho started >> "$0.log"\n'


def _program(folder: Path, name: str) -> Path:
    program = folder / name
    program.write_text(_SCRIPT, encoding="utf-8")
    program.chmod(0o755)
    return program


@pytest.fixture
def installed(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Path]:
    monkeypatch.setattr(tempfile, "tempdir", "/nonexistent")
    prepare_agent_start_guard(Path("/nonexistent"))
    yield tmp_path
    prepare_agent_start_guard(tmp_path_factory.getbasetemp())


def _plain(program: str, path: str) -> None:
    subprocess.Popen([program, "-p", "hello"], env={"PATH": path}).wait()


def _managed(program: str, path: str) -> None:
    options = SpawnOptions(env={"PATH": path})
    get_process_manager().spawn([program, "-p", "hello"], options).wait()


def _from_a_thread(program: str, path: str) -> None:
    with ThreadPoolExecutor(1) as pool:
        pool.submit(_managed, program, path).result()


def _terminal(program: str, path: str) -> None:
    options = PtySpawnOptions(env={"PATH": path})
    get_process_manager().spawn_pty([program, "-p", "hello"], options).wait()


@pytest.mark.parametrize("start", [_plain, _managed, _from_a_thread, _terminal])
@pytest.mark.parametrize("by_path", [True, False])
def test_an_installed_agent_is_never_started_and_the_test_is_named(
    request: pytest.FixtureRequest,
    installed: Path,
    start: Callable[[str, str], None],
    by_path: bool,
) -> None:
    claude = _program(installed, "claude")
    program = str(claude) if by_path else "claude"

    with pytest.raises(OSError, match="claude"):
        start(program, str(installed))

    assert take_refused_agent_start() == f"{request.node.nodeid} tried to start {program!r}"
    assert not (installed / "claude.log").exists()


@pytest.mark.parametrize("start", [_plain, _managed, _terminal])
def test_an_agent_that_is_not_installed_is_refused_too(
    installed: Path, start: Callable[[str, str], None]
) -> None:
    with pytest.raises(OSError, match="claude"):
        start("claude", str(installed))

    assert take_refused_agent_start().endswith("tried to start 'claude'")


def test_every_agent_of_the_registry_is_refused(installed: Path) -> None:
    for agent in builtin_agents().values():
        with pytest.raises(OSError, match="tests use a stand-in"):
            _plain(agent.cmd.split()[0], str(installed))
        assert take_refused_agent_start() != ""


def test_another_installed_program_starts(installed: Path) -> None:
    _program(installed, "linter")

    _plain("linter", str(installed))

    assert (installed / "linter.log").exists()
    assert take_refused_agent_start() == ""


@pytest.mark.parametrize("start", [_plain, _managed, _from_a_thread, _terminal])
@pytest.mark.parametrize("by_path", [True, False])
def test_a_stand_in_in_the_test_folder_starts(
    tmp_path: Path, start: Callable[[str, str], None], by_path: bool
) -> None:
    stand_in = _program(tmp_path, "claude")

    start(str(stand_in) if by_path else "claude", str(tmp_path))

    assert (tmp_path / "claude.log").exists()
    assert take_refused_agent_start() == ""


def test_an_agent_name_as_a_plain_argument_is_no_start() -> None:
    subprocess.run([sys.executable, "-c", "pass", "claude"], check=True)

    assert take_refused_agent_start() == ""
