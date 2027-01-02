from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest
from git import Git, GitCommandError

from ralph.agents.system_clock import SystemClock
from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.git.changes_unknown_error import ChangesUnknownError
from ralph.git.scoped_auto_commit import list_dirty_paths
from ralph.pipeline.state import PipelineState
from ralph.project_policy import cli_integration, finalization, round_landing
from ralph.project_policy.development_set_aside import development_work_set_aside
from ralph.project_policy.models import ReadinessResult, ReadinessStatus
from ralph.project_policy.pipeline_graph import PHASE_REMEDIATION
from ralph.workspace.scope import WorkspaceScope
from tests.project_policy.policy_corpus import seed_complete_corpus

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from ralph.project_policy.analysis import InvokePolicyAgent
    from ralph.workspace.protocol import Workspace

pytestmark = pytest.mark.subprocess_e2e

_MINE = "my unfinished edit\n"
_NO_ANSWER = GitCommandError("git status", 128, "fatal: unable to read the index")


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ("git", *args), cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def root(tmp_git_repo: Path) -> Path:
    (tmp_git_repo / "app.txt").write_text("base\n", encoding="utf-8")
    _git(tmp_git_repo, "add", "app.txt")
    _git(tmp_git_repo, "commit", "-qm", "app")
    (tmp_git_repo / "app.txt").write_text(_MINE, encoding="utf-8")
    return tmp_git_repo


@pytest.fixture
def waited(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    pauses: list[float] = []
    monkeypatch.setattr(SystemClock, "sleep", lambda _clock, seconds: pauses.append(seconds))
    return pauses


def _status_gives(
    monkeypatch: pytest.MonkeyPatch, answer: str | GitCommandError, when: Callable[[], bool]
) -> None:
    execute = Git.execute

    def answered(self: Git, command: list[str], *args: object, **kwargs: object) -> object:
        if "status" in command and "--" not in command and when():
            if isinstance(answer, GitCommandError):
                raise answer
            return answer
        return execute(self, command, *args, **kwargs)

    monkeypatch.setattr(Git, "execute", answered)


def _without_landing(
    scope: WorkspaceScope, _config: UnifiedConfig, user_owned: frozenset[str] | None
) -> tuple[str, ...] | None:
    return finalization.commit_policy_changes(scope, user_owned or frozenset())


def _start(
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    config: UnifiedConfig | None = None,
    land_round: round_landing.PolicyRoundLanding = _without_landing,
) -> tuple[list[str], list[str]]:
    invoked: list[str] = []
    emitted: list[str] = []

    def agent_factory(workspace: Workspace) -> InvokePolicyAgent:
        def agent(*, phase: str, prompt_path: str, progress_check: object = None) -> bool:
            del prompt_path, progress_check
            invoked.append(phase)
            if phase == PHASE_REMEDIATION:
                seed_complete_corpus(workspace)
            return True

        return agent

    monkeypatch.setattr(
        cli_integration,
        "run_policy_readiness_preflight",
        lambda *_args, **_kwargs: ReadinessResult(
            status=ReadinessStatus.REMEDIATION_REQUIRED, findings=[]
        ),
    )
    exit_code = cli_integration.run_project_policy_readiness(
        load_result=cli_integration.LoadResult(
            config=config or UnifiedConfig(),
            workspace_scope=WorkspaceScope(root=str(root), allowed_roots=[str(root)]),
            initial_state=PipelineState(phase="planning", policy_entry_phase="planning"),
            policy_bundle=None,
            run_id="test-your-edits",
        ),
        display_context=make_display_context(),
        emit_factory=emitted.append,
        invoke_remediation_agent_factory=agent_factory,
        is_tty=lambda: False,
        catchup_factory=lambda _config, _root: None,
        recover_integration=lambda _scope, _config: None,
        land_policy_round=land_round,
        land_readiness_commits=None if config else lambda _scope, _config: None,
    )
    assert exit_code == 0
    return invoked, emitted


@pytest.mark.usefixtures("waited")
@pytest.mark.parametrize("answer", [_NO_ANSWER, "", "## main"])
def test_a_start_without_an_answer_of_git_skips_the_round_and_says_so(
    monkeypatch: pytest.MonkeyPatch, root: Path, answer: str | GitCommandError
) -> None:
    head = _git(root, "rev-parse", "HEAD")
    _status_gives(monkeypatch, answer, lambda: True)

    invoked, emitted = _start(monkeypatch, root)

    assert _git(root, "rev-parse", "HEAD") == head
    assert (root / "app.txt").read_text(encoding="utf-8") == _MINE
    assert invoked == []
    assert len([line for line in emitted if "git status" in line]) == 1, emitted


@pytest.mark.usefixtures("waited")
def test_a_round_that_ends_without_an_answer_commits_nothing_and_keeps_the_work(
    monkeypatch: pytest.MonkeyPatch, root: Path
) -> None:
    head = _git(root, "rev-parse", "HEAD")
    _status_gives(monkeypatch, _NO_ANSWER, (root / "AGENTS.md").exists)

    invoked, _ = _start(monkeypatch, root)

    assert PHASE_REMEDIATION in invoked
    assert _git(root, "rev-parse", "HEAD") == head
    assert (root / "app.txt").read_text(encoding="utf-8") == _MINE
    assert (root / "AGENTS.md").exists()


@pytest.mark.usefixtures("waited")
def test_work_is_not_taken_for_set_aside_without_an_answer(
    monkeypatch: pytest.MonkeyPatch, root: Path
) -> None:
    _status_gives(monkeypatch, _NO_ANSWER, lambda: True)

    with pytest.raises(ChangesUnknownError), development_work_set_aside(root):
        pytest.fail("the landing started although nothing was set aside")

    assert (root / "app.txt").read_text(encoding="utf-8") == _MINE
    assert round_landing.committed_tree(root) == ""


def test_a_short_failure_of_git_is_asked_again(
    monkeypatch: pytest.MonkeyPatch, root: Path, waited: list[float]
) -> None:
    failures = [True, True]
    _status_gives(monkeypatch, _NO_ANSWER, lambda: bool(failures) and failures.pop())

    assert list_dirty_paths(root) == {"app.txt"}
    assert failures == []
    assert [pause for pause in waited if pause] == [0.5, 2.0]


@pytest.mark.timeout_seconds(30)
@pytest.mark.usefixtures("waited")
def test_a_landing_that_did_not_start_for_lack_of_an_answer_starts_again_and_is_pushed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, root: Path
) -> None:
    target = _git(root, "branch", "--show-current")
    origin = tmp_path / "origin.git"
    _git(root, "init", "-q", "--bare", "-b", target, str(origin))
    _git(root, "remote", "add", "origin", str(origin))
    _git(root, "push", "-q", "origin", target)
    start = _git(root, "rev-parse", "HEAD")
    _git(root, "switch", "-qc", "work")
    config = UnifiedConfig.model_validate(
        {
            "general": {
                "auto_integrate_enabled": True,
                "auto_integrate_remote_enabled": True,
                "auto_integrate_target": target,
            }
        }
    )
    unanswered = [True] * 3
    at_first_landing: list[str] = []
    land = round_landing.round_landing(conflict_resolver=None, rebase_stop_resolver=None)

    def land_round(
        scope: WorkspaceScope, settings: UnifiedConfig, user_owned: frozenset[str] | None
    ) -> Sequence[str] | None:
        refusals = land(scope, settings, user_owned)
        at_first_landing.append(_git(origin, "rev-parse", target))
        return refusals

    def after_the_first_commit() -> bool:
        return bool(unanswered) and _git(root, "rev-parse", "HEAD") != start and unanswered.pop()

    _status_gives(monkeypatch, _NO_ANSWER, after_the_first_commit)

    _start(monkeypatch, root, config, land_round)

    landed = _git(root, "rev-parse", "HEAD")
    assert unanswered == []
    assert at_first_landing[0] == start
    assert landed != start
    assert _git(origin, "rev-parse", target) == landed
    assert "app.txt" not in _git(root, "diff", "--name-only", start, landed).splitlines()
    assert (root / "app.txt").read_text(encoding="utf-8") == _MINE
