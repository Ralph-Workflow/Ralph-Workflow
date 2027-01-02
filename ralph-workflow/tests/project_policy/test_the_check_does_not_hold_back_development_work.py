from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.config.general_config import GeneralConfig
from ralph.config.models import UnifiedConfig
from ralph.git.scoped_auto_commit import list_dirty_paths
from ralph.pipeline.auto_integrate import auto_integrate_after_commit
from ralph.pipeline.rebase_state import RebaseState
from ralph.project_policy.round_landing import round_landing
from ralph.workspace.scope import WorkspaceScope

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(20)]

_POLICY = "docs/ralph-workflow-policy/verification-policy.md"
_PUT_OFF = "the project check has not run on it yet"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ("git", *args), cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def _commit(root: Path, name: str, content: str) -> None:
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(content, encoding="utf-8")
    _git(root, "add", "--", name)
    _git(root, "commit", "--quiet", "-m", name)


def _project(primary: Path, tmp_path: Path, fact: str) -> Path:
    _commit(primary, ".gitignore", ".agent/\n")
    _commit(primary, _POLICY, f"# V\n\n{fact}\n")
    _git(primary, "branch", "-M", "main")
    root = tmp_path / "feature"
    _git(primary, "worktree", "add", "--quiet", "-b", "feature", str(root))
    _commit(root, "policy.txt", "policy\n")
    return root


@pytest.fixture
def feature(tmp_git_repo: Path, tmp_path: Path) -> Path:
    gate = f"`sh -c 'echo run >> {tmp_path / 'checks'}'`"
    return _project(tmp_git_repo, tmp_path, f"RALPH-FACT: authoritative_verify_command: {gate}")


@pytest.fixture
def shown() -> Iterator[list[str]]:
    messages: list[str] = []
    sink = logger.add(lambda message: messages.append(str(message)), level="WARNING")
    yield messages
    logger.remove(sink)


def _checks(root: Path) -> int:
    log = root.parent / "checks"
    return log.read_text(encoding="utf-8").count("run") if log.exists() else 0


def _config() -> UnifiedConfig:
    general = GeneralConfig(
        auto_integrate_enabled=True,
        auto_integrate_target="main",
        auto_integrate_remote_enabled=False,
    )
    return UnifiedConfig(general=general)


def _land_policy_round(root: Path) -> None:
    landing = round_landing(conflict_resolver=None, rebase_stop_resolver=None)
    landing(WorkspaceScope(root), _config(), list_dirty_paths(root))


def _land_commit(root: Path) -> RebaseState:
    outcome = auto_integrate_after_commit(_config(), WorkspaceScope(root), RebaseState())
    assert outcome is not None
    assert _git(root, "rev-parse", "main") == _git(root, "rev-parse", "HEAD")
    return outcome


def test_the_check_waits_for_the_next_commit_when_work_was_set_aside(
    feature: Path, shown: list[str]
) -> None:
    (feature / "work.txt").write_text("development\n", encoding="utf-8")

    _land_policy_round(feature)

    head = _git(feature, "rev-parse", "HEAD")
    assert _git(feature, "rev-parse", "main") == head
    assert (feature / "work.txt").read_text(encoding="utf-8") == "development\n"
    assert _checks(feature) == 0
    assert f"{head} has landed, but {_PUT_OFF}" in shown[-1]
    assert "It will run with the next integrated commit" in shown[-1]

    _commit(feature, "work.txt", "development\n")
    assert not _land_commit(feature).gate_did_not_run
    assert _checks(feature) == 1


def test_a_commit_that_lands_beside_uncommitted_work_says_so_too(
    feature: Path, shown: list[str]
) -> None:
    (feature / "policy.txt").write_text("changed again\n", encoding="utf-8")

    outcome = _land_commit(feature)

    assert outcome.gate_did_not_run
    assert _checks(feature) == 0
    assert _PUT_OFF in "".join(shown)


def test_without_uncommitted_work_the_check_runs_right_away(
    feature: Path, shown: list[str]
) -> None:
    _land_policy_round(feature)

    assert _checks(feature) == 1
    assert _PUT_OFF not in "".join(shown)


def test_a_project_without_a_check_is_told_nothing(
    tmp_git_repo: Path, tmp_path: Path, shown: list[str]
) -> None:
    root = _project(tmp_git_repo, tmp_path, "")
    (root / "policy.txt").write_text("changed again\n", encoding="utf-8")

    assert not _land_commit(root).gate_did_not_run
    assert _PUT_OFF not in "".join(shown)
