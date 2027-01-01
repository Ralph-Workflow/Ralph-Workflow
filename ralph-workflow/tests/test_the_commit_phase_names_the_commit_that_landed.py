from __future__ import annotations

import dataclasses
import subprocess
from io import StringIO
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn
from unittest.mock import MagicMock

import pytest
from rich.console import Console

from ralph.config.enums import Verbosity
from ralph.config.models import UnifiedConfig
from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.pipeline import runner
from ralph.pipeline.auto_integrate import auto_integrate_after_commit
from ralph.pipeline.effects import CommitEffect
from ralph.pipeline.events import PipelineEvent
from ralph.pipeline.phase_transition import emit_phase_transition_if_changed
from ralph.pipeline.publication_gate import PublicationGateRun, check_publication_gate
from ralph.pipeline.rebase_state import RebaseState
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import load_policy
from ralph.workspace import WorkspaceScope
from tests._gate_passed_before import gate_passed_before
from tests._pipeline_deps_factory import make_test_pipeline_deps
from tests._scenario_git import commit_file, git

if TYPE_CHECKING:
    from collections.abc import Callable

pytestmark = [pytest.mark.subprocess_e2e, pytest.mark.timeout_seconds(30)]

_BUNDLE = load_policy(Path(__file__).resolve().parents[1] / "ralph" / "policy" / "defaults")
_CONFIG = UnifiedConfig.model_validate(
    {"general": {"auto_integrate_enabled": True, "auto_integrate_target": "main"}}
)
_PASSED = PublicationGateRun(exit_code=0, output="")
_RED = PublicationGateRun(exit_code=1, output="lint failed\n")
_TIMED_OUT = PublicationGateRun(exit_code=124, output="still testing\n", timed_out=True)
_TIME_ONLY = PublicationGateRun(
    exit_code=2, output="Lint exceeded its 60 second timeout\n❌ Lint failed in 60.2s\n"
)
_UNPROVEN = PublicationGateRun(exit_code=2, output="test budget exhausted — wall clock exceeded\n")
_INTERRUPTED = PublicationGateRun(exit_code=-15, output="")
_NOT_STARTED = PublicationGateRun(exit_code=127, output="/bin/sh: 1: make: not found\n")


@pytest.fixture
def run(tmp_git_repo: Path, tmp_path: Path) -> Path:
    git(tmp_git_repo, "checkout", "-q", "-B", "main")
    root = tmp_path / "run"
    git(tmp_git_repo, "worktree", "add", "-q", "-b", "run", str(root))
    return root


def _head(root: Path) -> str:
    return git(root, "rev-parse", "HEAD")[:8]


def _declare_gate(root: Path) -> None:
    policy = root / "docs" / "ralph-workflow-policy" / "verification-policy.md"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(
        "# Verification\n\nRALPH-FACT: authoritative_verify_command: `make verify`\n",
        encoding="utf-8",
    )


def _check_gate(root: Path, result: PublicationGateRun) -> None:
    _declare_gate(root)
    check_publication_gate(root, "HEAD", runner=lambda *_: result)


def _land(root: Path) -> RebaseState:
    outcome = auto_integrate_after_commit(_CONFIG, WorkspaceScope(root), RebaseState())
    assert outcome is not None
    return outcome


def _landed_here() -> RebaseState:
    return RebaseState(fast_forwarded=True, last_target="main")


def _close_line(
    root: Path, monkeypatch: pytest.MonkeyPatch, integrate: Callable[[], RebaseState]
) -> tuple[str, str]:
    stream = StringIO()
    console = Console(file=stream, force_terminal=False, width=200, color_system=None)
    context = make_display_context(console=console, env={})
    display = ParallelDisplay(context, workspace_root=root)
    committed: list[str] = []

    def commit(*_a: object, **_k: object) -> PipelineEvent:
        commit_file(root, "work.txt", "work\n", "feat: work")
        committed.append(_head(root))
        display.record_artifact_outcome(f"sha={committed[0]}")
        return PipelineEvent.COMMIT_SUCCESS

    monkeypatch.setattr(
        runner,
        "call_determine_effect_from_policy",
        lambda *_a, **_k: CommitEffect(message_file="message.md"),
    )
    monkeypatch.setattr(runner, "materialize_agent_prompt_if_needed", lambda *_a, **_k: None)
    monkeypatch.setattr(runner, "execute_effect_with_optional_display", commit)
    state = PipelineState(phase="development_commit")
    display.begin_phase(state.phase)
    after = runner.run_pipeline_step(
        state=state,
        policy_bundle=_BUNDLE,
        workspace_scope=WorkspaceScope(root),
        config=_CONFIG,
        display=display,
        display_context=context,
        verbosity=Verbosity.NORMAL,
        registry=MagicMock(),
        pipeline_subscriber=None,
        pipeline_deps=dataclasses.replace(
            make_test_pipeline_deps(display_context=context),
            auto_integrate_resolver=lambda *_a: integrate(),
        ),
    )
    assert isinstance(after, PipelineState)
    emit_phase_transition_if_changed(
        display,
        state.phase,
        after,
        verbosity=Verbosity.NORMAL,
        pipeline_policy=_BUNDLE.pipeline,
    )
    output = stream.getvalue()
    line = next(line for line in output.splitlines() if "phase=development_commit" in line)
    assert ("⚠ Development Commit" in output) is ("exit=landed" in line)
    return line, committed[0]


def _remote(tmp_path: Path, main: Path, *, refuses: bool) -> Path:
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(main, "remote", "add", "origin", str(origin))
    git(main, "push", "-q", "-u", "origin", "main")
    if refuses:
        hook = origin / "hooks" / "pre-receive"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
    return origin


def test_a_commit_rewritten_while_landing_is_named_by_its_landed_sha(
    run: Path, tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit_file(tmp_git_repo, "other.txt", "other\n", "feat: other work")

    line, committed = _close_line(run, monkeypatch, lambda: _land(run))

    assert _head(run) == _head(tmp_git_repo) != committed
    assert f"sha={_head(run)} (was {committed}) exit=produced" in line


def test_a_commit_that_landed_unchanged_is_named_once(
    run: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    line, committed = _close_line(run, monkeypatch, lambda: _land(run))

    assert f"sha={committed} exit=produced" in line


def test_a_change_that_main_already_has_is_not_named_as_the_new_commit(
    run: Path, tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit_file(tmp_git_repo, "work.txt", "work\n", "feat: the same work")
    git(tmp_git_repo, "commit", "-q", "--amend", "--no-edit", "--date=2020-01-01T00:00:00Z")

    line, committed = _close_line(run, monkeypatch, lambda: _land(run))

    assert f"sha={committed} already on main as {_head(tmp_git_repo)} exit=" in line


@pytest.mark.parametrize(
    ("result", "word"),
    [
        pytest.param(_RED, "red", id="red"),
        pytest.param(_TIMED_OUT, "timed out", id="timed-out"),
        pytest.param(_NOT_STARTED, "could not start", id="not-started"),
        pytest.param(_TIME_ONLY, "failed on time only", id="time-only"),
        pytest.param(_INTERRUPTED, "interrupted", id="interrupted"),
        pytest.param(_UNPROVEN, "failed, cause unproven", id="unproven"),
    ],
)
@pytest.mark.parametrize("passed_before", [False, True])
def test_the_line_says_what_is_wrong_with_the_gate(
    run: Path,
    monkeypatch: pytest.MonkeyPatch,
    result: PublicationGateRun,
    word: str,
    passed_before: bool,
) -> None:
    if passed_before:
        _declare_gate(run)
        gate_passed_before(run)

    def integrate() -> RebaseState:
        _check_gate(run, result)
        return _landed_here()

    line, _ = _close_line(run, monkeypatch, integrate)

    assert f"exit=landed, publication gate {word} (" in line


@pytest.mark.parametrize(
    ("refuses", "result", "word"),
    [
        pytest.param(False, _PASSED, "produced", id="pushed"),
        pytest.param(True, _PASSED, "landed locally, not pushed", id="refused"),
        pytest.param(
            True, _RED, "landed locally, not pushed, publication gate red", id="refused-gate-red"
        ),
    ],
)
def test_a_refused_push_is_not_shown_as_landed(
    run: Path,
    tmp_git_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    refuses: bool,
    result: PublicationGateRun,
    word: str,
) -> None:
    origin = _remote(tmp_path, tmp_git_repo, refuses=refuses)

    def integrate() -> RebaseState:
        outcome = _land(run)
        _check_gate(run, result)
        return outcome

    line, committed = _close_line(run, monkeypatch, integrate)

    assert (git(origin, "rev-parse", "main")[:8] == committed) is not refuses
    assert f"sha={committed} exit={word} (" in line


def _no_slot(*_: object) -> None:
    return None


def _breaks(*_: object) -> NoReturn:
    raise OSError("no temporary folder")


@pytest.mark.parametrize("gate", [_no_slot, _breaks], ids=["no-slot", "internal-error"])
@pytest.mark.parametrize(
    ("refuses", "place"), [(False, "landed"), (True, "landed locally, not pushed")]
)
def test_a_gate_that_ralph_could_not_run_is_named(
    run: Path,
    tmp_git_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    gate: Callable[..., None],
    refuses: bool,
    place: str,
) -> None:
    _remote(tmp_path, tmp_git_repo, refuses=refuses)
    _declare_gate(run)
    git(run, "add", "-A")
    git(run, "commit", "-q", "-m", "docs: declare the gate")
    monkeypatch.setattr("ralph.pipeline.publication_gate.run_declared_gate", gate)

    line, _ = _close_line(run, monkeypatch, lambda: _land(run))

    assert f"exit={place}, publication gate did not run (" in line


def test_a_landing_that_adds_nothing_needs_no_gate(
    run: Path, tmp_git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _declare_gate(tmp_git_repo)
    git(tmp_git_repo, "add", "-A")
    git(tmp_git_repo, "commit", "-q", "-m", "docs: declare the gate")
    commit_file(tmp_git_repo, "work.txt", "work\n", "feat: the same work")
    monkeypatch.setattr("ralph.pipeline.publication_gate.run_declared_gate", _no_slot)

    line, _ = _close_line(run, monkeypatch, lambda: _land(run))

    assert "publication gate" not in line


def test_a_refused_push_is_named_even_when_git_does_not_say_what_the_gate_checked(
    run: Path, tmp_git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _remote(tmp_path, tmp_git_repo, refuses=True)

    def no_answer(*_: object) -> NoReturn:
        raise subprocess.TimeoutExpired("git rev-parse", 30)

    def integrate() -> RebaseState:
        outcome = _land(run)
        _check_gate(run, _RED)
        monkeypatch.setattr("ralph.pipeline.landed_commit.commit_tree", no_answer)
        return outcome

    line, _ = _close_line(run, monkeypatch, integrate)

    assert "exit=landed locally, not pushed (" in line


def test_a_remote_that_cannot_be_reached_is_not_shown_as_pushed(
    run: Path, tmp_git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    origin = _remote(tmp_path, tmp_git_repo, refuses=False)
    origin.rename(tmp_path / "gone.git")

    line, _ = _close_line(run, monkeypatch, lambda: _land(run))

    assert "exit=landed locally, not pushed (" in line


def test_a_commit_that_did_not_land_keeps_its_own_sha(
    run: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    line, committed = _close_line(run, monkeypatch, lambda: RebaseState(fast_forwarded=False))

    assert f"sha={committed} exit=produced" in line
