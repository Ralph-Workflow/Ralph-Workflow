from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.config.models import UnifiedConfig
from ralph.git.remote_push import PushStatus, push_branch_to_single_remote
from ralph.pipeline.auto_integrate_remote_push import (
    push_target_after_landing,
    reconcile_after_rejected_push,
)
from ralph.pipeline.rebase_state import RebaseState

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

pytestmark = [
    pytest.mark.subprocess_e2e,
    pytest.mark.timeout_seconds(20),
    pytest.mark.usefixtures("instant_push_retries"),
]

_CALM = ("INFO", "main moved on origin while pushing; trying again")
_WORDS = "main is at fc41c3c68 but expected 62c81f1ff, fetch first"
_REFUSE = f"echo '{_WORDS}' >&2; exit 1"


def _git(cwd: Path, *args: str) -> str:
    identity = ("-c", "user.name=Test", "-c", "user.email=test@example.com")
    return subprocess.run(
        ("git", *identity, *args), cwd=cwd, capture_output=True, text=True, check=True, timeout=20
    ).stdout.strip()


def _hook(git_dir: Path, name: str, script: str) -> None:
    hook = git_dir / "hooks" / name
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\n{script}\n")
    hook.chmod(0o755)


class _Runs:
    def __init__(self, root: Path) -> None:
        self.remote = root / "remote.git"
        self.ours = root / "ours"
        self.theirs = root / "theirs"
        _git(root, "init", "-q", "--bare", "-b", "main", str(self.remote))
        _git(root, "init", "-q", "-b", "main", str(self.ours))
        _git(self.ours, "config", "user.name", "Test")
        _git(self.ours, "config", "user.email", "test@example.com")
        _git(self.ours, "commit", "-q", "--allow-empty", "-m", "start")
        _git(self.ours, "remote", "add", "origin", str(self.remote))
        _git(self.ours, "push", "-q", "origin", "main")
        _git(root, "clone", "-q", str(self.remote), str(self.theirs))
        _git(self.ours, "commit", "-q", "--allow-empty", "-m", "ours")

    def tip(self, where: Path) -> str:
        return _git(where, "rev-parse", "refs/heads/main")

    def let_theirs_push_first(self) -> None:
        _git(self.theirs, "commit", "-q", "--allow-empty", "-m", "theirs")
        _hook(
            self.remote,
            "pre-receive",
            f"rm {self.remote}/hooks/pre-receive\n"
            "unset GIT_QUARANTINE_PATH GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_DIR\n"
            f"git -C {self.theirs} push -q origin main",
        )


@pytest.fixture
def runs(tmp_path: Path) -> _Runs:
    return _Runs(tmp_path)


@pytest.fixture
def shown() -> Iterator[list[tuple[str, str]]]:
    seen: list[tuple[str, str]] = []
    sink = logger.add(
        lambda message: seen.append((message.record["level"].name, message.record["message"])),
        level="INFO",
        filter=lambda record: "push" in str(record["message"]),
    )
    yield seen
    logger.remove(sink)


def _config() -> UnifiedConfig:
    return UnifiedConfig.model_validate(
        {"general": {"auto_integrate_remote_enabled": True, "auto_integrate_remote": "origin"}}
    )


def _landed() -> RebaseState:
    return RebaseState(last_action="rebased", last_target="main", fast_forwarded=True)


def test_two_real_pushes_at_once_are_one_calm_line_and_both_land(
    runs: _Runs, shown: list[tuple[str, str]]
) -> None:
    runs.let_theirs_push_first()

    landed = push_target_after_landing(_config(), runs.ours, "main", _landed())
    assert landed.last_push_status == "non_fast_forward"
    settled = reconcile_after_rejected_push(_config(), runs.ours, "main", landed)

    assert settled.last_push_status == "pushed"
    assert runs.tip(runs.remote) == runs.tip(runs.ours)
    _git(runs.remote, "merge-base", "--is-ancestor", runs.tip(runs.theirs), "main")
    assert shown == [_CALM]


@pytest.mark.parametrize("hook", ["pre-receive", "update"])
def test_a_hook_that_speaks_like_a_race_is_a_warning_with_its_words(
    runs: _Runs, shown: list[tuple[str, str]], hook: str
) -> None:
    _hook(runs.remote, hook, _REFUSE)

    push_target_after_landing(_config(), runs.ours, "main", _landed())
    reconcile_after_rejected_push(_config(), runs.ours, "main", _landed())

    assert [level for level, _ in shown] == ["WARNING", "WARNING"]
    assert all(_WORDS in message and "hook declined" in message for _, message in shown)


def test_a_pre_push_hook_does_not_stop_the_push(runs: _Runs) -> None:
    _hook(runs.ours / ".git", "pre-push", _REFUSE)

    assert push_branch_to_single_remote(runs.ours, "main", remote="origin").success
    assert runs.tip(runs.remote) == runs.tip(runs.ours)


def test_an_unreachable_remote_is_never_called_a_race(
    runs: _Runs, shown: list[tuple[str, str]]
) -> None:
    _git(runs.ours, "remote", "set-url", "origin", str(runs.remote / "gone"))

    result = push_branch_to_single_remote(runs.ours, "main", remote="origin")
    reconcile_after_rejected_push(_config(), runs.ours, "main", _landed())

    assert (result.status, result.lost_race) == (PushStatus.UNREACHABLE, False)
    [(level, warning)] = [line for line in shown if "unpublished" in line[1]]
    assert level == "WARNING"
    assert "remote unreachable" in warning
