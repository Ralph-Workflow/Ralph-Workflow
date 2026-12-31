from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from git.exc import GitCommandError
from loguru import logger

from ralph.agents.timeout_clock import FakeClock
from ralph.config.enums import Verbosity
from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.git import git_command_queue
from ralph.git.merge import unmerged_paths
from ralph.pipeline import checkpoint, runner
from ralph.pipeline.accepted_conflict_deletions import accepted_deletions_notice
from ralph.pipeline.conflict_resolution import driver as driver_module
from ralph.pipeline.conflict_resolution.declared_deletions import DECLARATION_PATH
from ralph.pipeline.conflict_resolution.session import ResolutionSession
from ralph.pipeline.effects import InvokeAgentEffect
from ralph.pipeline.events import AnalysisDecisionEvent
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import cached_default_policy_bundle
from ralph.prompts.materialize import (
    PromptPhaseContext,
    PromptPhaseOptions,
    materialize_prompt_for_phase,
)
from ralph.prompts.types import SessionCapabilities, SessionDrain
from ralph.recovery.agent_failure_ledger import AgentFailureLedger
from ralph.recovery.controller import RecoveryController, RecoveryControllerOptions
from ralph.workspace.fs import FsWorkspace
from ralph.workspace.scope import WorkspaceScope
from tests._conflict_attempt_evidence import attempt_result_showing_work
from tests._pipeline_deps_factory import make_test_pipeline_deps
from tests.test_conflict_resolution_pipeline import _FakeDisplay, _run
from tests.test_pending_merge_commit_recovery import _commit, _git

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from ralph.git.git_call_class import GitCallClass
    from ralph.git.git_run_result import GitRunResult
    from ralph.git.subprocess_runner import GitRunOptions

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(10)]

_HEADING = "FILES DELETED WHILE RESOLVING A CONFLICT"
_RECORD = ".agent/tmp/accepted_conflict_deletions.json"
_BASE = "one\ntwo\nthree\n"
_OURS = "one\ntwo\nthree\nkept elsewhere\nreworded elsewhere\n"
_THEIRS = "one\ntwo\nthree\ngone for good\n"


def _conflict(root: Path, how: str) -> None:
    _commit(root, "old.py", _BASE)
    _commit(root, "new.py", "kept elsewhere\nREWORDED\n")
    if how == "stash":
        (root / "old.py").write_text(_THEIRS, encoding="utf-8")
        _git(root, "stash")
        _commit(root, "old.py", _OURS)
        _git(root, "stash", "apply")
    else:
        _git(root, "checkout", "-q", "-b", "side")
        _commit(root, "old.py", _THEIRS)
        _git(root, "checkout", "-q", "-")
        _commit(root, "old.py", _OURS)
        _git(root, "merge", "side")
    assert unmerged_paths(root) == ["old.py"]


def _declare(root: Path, now_in: str = "new.py") -> None:
    path = root / DECLARATION_PATH
    declaration: dict[str, object] = json.loads(path.read_text(encoding="utf-8"))
    entry = {
        "path": "old.py",
        "version_2_is_now_in": [now_in],
        "version_3_is_now_in": [],
        "reason": "split into new.py",
    }
    path.write_text(json.dumps({**declaration, "deletions": [entry]}), encoding="utf-8")


def _session() -> ResolutionSession:
    clock = FakeClock()
    ledger = AgentFailureLedger(clock=clock)
    return ResolutionSession(
        max_rounds_per_stop=2,
        ledger=ledger,
        recovery_controller=RecoveryController(
            ledger=ledger, options=RecoveryControllerOptions(clock=clock)
        ),
    )


def _resolve(
    root: Path, monkeypatch: pytest.MonkeyPatch, *, declare_in_round: int, now_in: str = "new.py"
) -> tuple[bool, list[str], list[str]]:
    monkeypatch.setattr(driver_module, "resolution_chain_agents", lambda _b: ("claude",))
    session = _session()
    display = _FakeDisplay()
    prompts: list[str] = []

    def _agent(name: str, prompt: Path, round_index: int) -> bool:
        prompts.append(prompt.read_text(encoding="utf-8"))
        (root / "old.py").unlink(missing_ok=True)
        (root / "made.py").write_text("made by the agent\n", encoding="utf-8")
        if round_index == declare_in_round:
            _declare(root, now_in)
        session.last_attempt_result = attempt_result_showing_work(True)
        return True

    resolved = _run(root, invoke=_agent, display=display, session=session)
    return resolved, prompts, display.warn_lines


@pytest.mark.parametrize("how", ["merge", "stash"])
def test_a_declared_deletion_is_staged_and_reaches_the_analysis(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    _conflict(tmp_git_repo, how)

    resolved, prompts, lines = _resolve(tmp_git_repo, monkeypatch, declare_in_round=1)

    assert resolved
    assert DECLARATION_PATH in prompts[0]
    assert unmerged_paths(tmp_git_repo) == []
    assert _git(tmp_git_repo, "ls-files", "old.py").stdout == ""
    notice = accepted_deletions_notice(tmp_git_repo)
    for told in (notice, "\n".join(lines)):
        assert "`old.py`" in told
        assert (
            "now in `new.py`; lines it had added: 2, of these not found there word for word: 1"
            in told
        )
        assert (
            "now in nowhere; lines it had added: 1, of these not found there word for word: 1"
            in told
        )
        assert '"split into new.py"' in told


def test_an_undeclared_deletion_is_confirmed_in_the_next_round(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _conflict(tmp_git_repo, "merge")
    (tmp_git_repo / "untracked.py").write_text("kept elsewhere\n", encoding="utf-8")

    resolved, prompts, lines = _resolve(
        tmp_git_repo, monkeypatch, declare_in_round=2, now_in="untracked.py"
    )

    assert resolved
    assert "`:3:old.py` (not accepted: it has no entry)" in prompts[1]
    assert any(
        "both sides still have a version of it and it has no entry" in line for line in lines
    )


def test_a_file_the_agent_only_just_made_holds_nothing_safely(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _conflict(tmp_git_repo, "merge")

    resolved, prompts, _lines = _resolve(
        tmp_git_repo, monkeypatch, declare_in_round=1, now_in="made.py"
    )

    assert not resolved
    assert "`made.py`, which was no project file when the conflict began" in prompts[1]


@pytest.mark.parametrize(("kept", "accepted"), [("", True), ("content\n", False)])
def test_an_empty_file_is_kept_only_if_the_side_that_kept_it_has_it_empty(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch, kept: str, accepted: bool
) -> None:
    _commit(tmp_git_repo, "old.py", _BASE)
    _git(tmp_git_repo, "checkout", "-q", "-b", "side")
    _commit(tmp_git_repo, "old.py", kept)
    _git(tmp_git_repo, "checkout", "-q", "-")
    _git(tmp_git_repo, "rm", "-q", "old.py")
    _git(tmp_git_repo, "commit", "-qm", "delete")
    _git(tmp_git_repo, "merge", "side")
    assert unmerged_paths(tmp_git_repo) == ["old.py"]
    session = _session()

    def _agent(name: str, prompt: Path, round_index: int) -> bool:
        (tmp_git_repo / "old.py").write_text("", encoding="utf-8")
        session.last_attempt_result = attempt_result_showing_work(True)
        return True

    monkeypatch.setattr(driver_module, "resolution_chain_agents", lambda _b: ("claude",))

    assert _run(tmp_git_repo, invoke=_agent, display=_FakeDisplay(), session=session) is accepted
    assert unmerged_paths(tmp_git_repo) == ([] if accepted else ["old.py"])


def test_the_declaration_of_an_earlier_conflict_does_not_count_again(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _conflict(tmp_git_repo, "merge")
    earlier = tmp_git_repo / DECLARATION_PATH
    earlier.parent.mkdir(parents=True, exist_ok=True)
    earlier.write_text(json.dumps({"stop": "0123456789abcdef", "deletions": []}), encoding="utf-8")
    _declare(tmp_git_repo)

    resolved, _prompts, _lines = _resolve(tmp_git_repo, monkeypatch, declare_in_round=0)

    assert not resolved
    assert unmerged_paths(tmp_git_repo) == ["old.py"]
    assert accepted_deletions_notice(tmp_git_repo) == ""


def _analysis_prompt(root: Path) -> str:
    policy = cached_default_policy_bundle()
    workspace = FsWorkspace(root)
    for name in ("PROMPT.md", ".agent/PLAN.md", ".agent/artifacts/plan.md"):
        workspace.write(name, "# Plan\n")
    path = materialize_prompt_for_phase(
        PromptPhaseContext(
            phase="development_analysis",
            workspace=workspace,
            pipeline_policy=policy.pipeline,
            session_caps=SessionCapabilities.defaults_for_drain(SessionDrain.DEVELOPMENT),
            workspace_root=root,
        ),
        PromptPhaseOptions(artifacts_policy=policy.artifacts),
    )
    return workspace.read(path)


def _analysis_decides(root: Path, monkeypatch: pytest.MonkeyPatch, decision: str) -> str:
    context = make_display_context()
    phase = "development_analysis"
    effect = InvokeAgentEffect(agent_name="a", phase=phase, prompt_file="a.md")
    event = AnalysisDecisionEvent(phase, decision)
    monkeypatch.setattr(checkpoint, "save", lambda *_a, **_k: None)
    monkeypatch.setattr(runner, "materialize_agent_prompt_if_needed", lambda *_a, **_k: None)
    monkeypatch.setattr(runner, "call_determine_effect_from_policy", lambda *_a, **_k: effect)
    for name in ("invoke_execute_effect_with_optional_display", "phase_event_after_agent_run"):
        monkeypatch.setattr(runner, name, lambda *_a, **_k: event)
    runner.run_pipeline_step(
        state=PipelineState(phase=phase),
        policy_bundle=cached_default_policy_bundle(),
        workspace_scope=WorkspaceScope(root),
        config=UnifiedConfig.model_validate({"general": {"auto_integrate_enabled": False}}),
        display=ParallelDisplay(context),
        display_context=context,
        verbosity=Verbosity.QUIET,
        registry=MagicMock(),
        pipeline_subscriber=None,
        pipeline_deps=make_test_pipeline_deps(display_context=context),
        _cycle_sample_box=[None],
        _development_sample_box=[None],
    )
    return (root / _RECORD).read_text(encoding="utf-8")


def test_the_notice_stays_until_an_analysis_that_saw_it_accepts_the_work(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _conflict(tmp_git_repo, "stash")
    assert _resolve(tmp_git_repo, monkeypatch, declare_in_round=1)[0]

    assert "old.py" in _analysis_decides(tmp_git_repo, monkeypatch, "completed")
    assert _HEADING in _analysis_prompt(tmp_git_repo)
    assert "old.py" in _analysis_decides(tmp_git_repo, monkeypatch, "request_changes")
    _commit(tmp_git_repo, "main_moved.py", "x\n")
    assert _HEADING in _analysis_prompt(tmp_git_repo)

    assert "old.py" not in _analysis_decides(tmp_git_repo, monkeypatch, "completed")
    assert accepted_deletions_notice(tmp_git_repo) == ""


def test_the_notice_ends_when_the_file_is_back(
    tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _conflict(tmp_git_repo, "stash")
    assert _resolve(tmp_git_repo, monkeypatch, declare_in_round=1)[0]
    (tmp_git_repo / "old.py").write_text("back\n", encoding="utf-8")

    assert accepted_deletions_notice(tmp_git_repo) == ""


@pytest.mark.parametrize(
    ("failing", "resolves", "told"),
    [
        ("git-conflict-project-files", False, "no deletion counts as declared"),
        ("git-deleted-conflict-version", True, "its lines could not be counted"),
        ("version_names", True, "version 2 (`"),
    ],
)
@pytest.mark.parametrize(
    "error", [subprocess.TimeoutExpired("git", 1), GitCommandError("git", 128), RuntimeError("x")]
)
def test_a_failing_git_call_never_undoes_a_resolution(
    tmp_git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    failing: str,
    resolves: bool,
    told: str,
    error: Exception,
) -> None:
    real = git_command_queue.route_run_git

    def route(
        args: Sequence[str],
        *,
        cwd: Path | None,
        label: str,
        options: GitRunOptions | None = None,
        call_class: GitCallClass | None = None,
    ) -> GitRunResult:
        if label == failing:
            raise error
        return real(args, cwd=cwd, label=label, options=options, call_class=call_class)

    def no_names(_root: Path, _target: str, *, rebasing: bool) -> dict[int, str]:
        raise error

    logged: list[str] = []
    monkeypatch.setattr(git_command_queue, "route_run_git", route)
    if failing == "version_names":
        monkeypatch.setattr(driver_module, "version_names", no_names)
    _conflict(tmp_git_repo, "merge")
    sink = logger.add(logged.append, format="{message}")
    try:
        resolved, _prompts, lines = _resolve(tmp_git_repo, monkeypatch, declare_in_round=1)
    finally:
        logger.remove(sink)

    assert resolved is resolves
    assert told in "\n".join([*lines, *logged])
    assert ("`old.py`" in accepted_deletions_notice(tmp_git_repo)) is resolves
