from __future__ import annotations

import os
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest

from ralph.process import manager
from ralph.process.manager import (
    SpawnOptions,
    default_sync_process_factory,
    find_parent_death_launcher,
    parent_death_invocation,
)

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [
    pytest.mark.skipif(not sys.platform.startswith("linux"), reason="uses PR_SET_PDEATHSIG"),
    pytest.mark.skipif(
        find_parent_death_launcher() is None, reason="setpriv cannot set a death signal"
    ),
]


def _git_script(tmp_path: Path) -> Path:
    script = tmp_path / "git"
    script.write_text(
        "#!/bin/sh\n"
        'echo "$(readlink /proc/$$/cwd)|$MARK|$*"\n'
        'echo "$PPID"\n'
        '[ -z "$DUMP" ] || exec setpriv --dump\n'
        "exit 7\n"
    )
    script.chmod(0o755)
    return script


def _launch(script: Path, *arguments: str, cwd: Path, **env: str) -> tuple[int, list[str]]:
    child = default_sync_process_factory(
        [str(script), *arguments],
        SpawnOptions(cwd=str(cwd), env={**os.environ, **env}, stdout=subprocess.PIPE),
    )
    output = child.communicate(timeout=5)[0] or b""
    return child.wait(timeout=5), output.decode().splitlines()


def _refuse_fork(command: object) -> None:
    raise AssertionError(f"forked Ralph to start {command}")


def test_git_is_launched_as_asked_without_forking_ralph(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(manager, "death_preexec", _refuse_fork)

    returncode, lines = _launch(
        _git_script(tmp_path), "a b", "$HOME", "", cwd=tmp_path, MARK="kept"
    )

    assert lines == [f"{tmp_path}|kept|a b $HOME ", str(os.getpid())]
    assert returncode == 7


def test_git_launched_without_a_fork_is_told_to_stop_when_ralph_dies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(manager, "death_preexec", _refuse_fork)

    _, lines = _launch(_git_script(tmp_path), cwd=tmp_path, DUMP="1")

    assert "Parent death signal: TERM" in lines


def test_git_never_starts_when_its_parent_died_during_start_up(tmp_path: Path) -> None:
    launcher = find_parent_death_launcher()
    assert launcher is not None
    dead_parent = default_sync_process_factory(["true"], SpawnOptions())
    dead_parent.wait(timeout=5)
    orphaned = default_sync_process_factory(
        parent_death_invocation(launcher, [str(_git_script(tmp_path))], parent_pid=dead_parent.pid),
        SpawnOptions(stdout=subprocess.PIPE),
    )

    assert orphaned.communicate(timeout=5)[0] == b""
    assert orphaned.wait(timeout=5) != 7


def test_a_missing_git_is_still_reported_as_not_found(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        default_sync_process_factory([str(tmp_path / "git")], SpawnOptions())


def test_git_is_forked_when_setpriv_cannot_set_a_death_signal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(manager, "PARENT_DEATH_LAUNCHER", None)

    _, lines = _launch(_git_script(tmp_path), cwd=tmp_path, DUMP="1")

    assert "Parent death signal: TERM" in lines


def test_a_setpriv_without_the_death_signal_option_is_not_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("setpriv", "sh"):
        (tmp_path / name).write_text("#!/bin/sh\n")
        (tmp_path / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))

    assert find_parent_death_launcher() is None
