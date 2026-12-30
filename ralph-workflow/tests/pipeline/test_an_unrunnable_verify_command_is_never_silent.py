from __future__ import annotations

from io import StringIO
from typing import TYPE_CHECKING

import pytest
from loguru import logger
from rich.console import Console

from ralph.config.enums import Verbosity
from ralph.display.context import make_display_context
from ralph.display.parallel_display import ParallelDisplay
from ralph.pipeline.phase_transition import emit_phase_transition_if_changed
from ralph.pipeline.publication_gate import (
    PublicationGateRun,
    check_publication_gate,
    red_gate_planning_notice,
    resolve_publication_gate,
)
from ralph.pipeline.state import PipelineState
from ralph.policy.loader import cached_default_policy_bundle

if TYPE_CHECKING:
    from pathlib import Path

_PROSE = "make verify (runs tools/check.sh .)"
_POLICY = "docs/ralph-workflow-policy/verification-policy.md"


def _declare(root: Path, value: str) -> None:
    policy = root / _POLICY
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text(
        f"# Verification\n\nRALPH-FACT: authoritative_verify_command: {value}\n", encoding="utf-8"
    )


def _never_runs(command: str, _cwd: Path, _timeout: float) -> PublicationGateRun:
    raise AssertionError(f"a guessed command must not run: {command}")


def _phase_close(root: Path) -> str:
    stream = StringIO()
    console = Console(file=stream, force_terminal=False, width=200, color_system=None)
    display = ParallelDisplay(make_display_context(console=console, env={}), workspace_root=root)
    display.begin_phase("planning")
    emit_phase_transition_if_changed(
        display,
        "planning",
        PipelineState(phase="development"),
        verbosity=Verbosity.VERBOSE,
        pipeline_policy=cached_default_policy_bundle().pipeline,
    )
    return stream.getvalue()


def test_every_landing_says_that_the_project_check_did_not_run(tmp_path: Path) -> None:
    _declare(tmp_path, _PROSE)
    errors: list[str] = []
    sink = logger.add(lambda message: errors.append(str(message)), level="ERROR")
    try:
        for tree in ("a" * 40, "b" * 40, "c" * 40):
            check_publication_gate(
                tmp_path, "HEAD", runner=_never_runs, tree_of=lambda _r, _c, tree=tree: tree
            )
    finally:
        logger.remove(sink)

    said = [line for line in errors if "project check did not run" in line]
    assert len(said) == 3
    assert not any("unpublished" in line for line in said)


def test_every_phase_close_names_the_line_until_it_is_repaired(tmp_path: Path) -> None:
    _declare(tmp_path, _PROSE)

    assert f"project check did not run: {_POLICY}:3" in _phase_close(tmp_path)
    assert f"project check did not run: {_POLICY}:3" in _phase_close(tmp_path)

    _declare(tmp_path, "make verify")
    assert "project check did not run" not in _phase_close(tmp_path)


def test_planning_hears_of_the_unrunnable_command_on_any_tree(tmp_path: Path) -> None:
    _declare(tmp_path, _PROSE)

    def refuse(_root: Path, _commit: str) -> str:
        raise RuntimeError("git is busy")

    notice = red_gate_planning_notice(tmp_path, tree_of=refuse)

    assert "THE PROJECT CHECK DID NOT RUN" in notice
    assert f"{_POLICY}:3" in notice
    assert "IS RED" not in notice


@pytest.mark.parametrize(
    "value",
    [
        "PROJECT-FACT-UNRESOLVED",
        "RALPH-PENDING (assumed 2026-07-12); review trigger: once a build exists",
        "none \u2014 no build yet (prototype)",
    ],
)
def test_a_deferred_or_absent_command_is_not_a_broken_one(tmp_path: Path, value: str) -> None:
    _declare(tmp_path, value)

    assert resolve_publication_gate(tmp_path) is None
    assert red_gate_planning_notice(tmp_path) == ""
    assert "project check did not run" not in _phase_close(tmp_path)


def test_a_replaced_command_does_not_inherit_the_limit_of_the_old_one(tmp_path: Path) -> None:
    limits: list[float] = []

    def run(_command: str, _cwd: Path, timeout: float) -> PublicationGateRun:
        limits.append(timeout)
        return PublicationGateRun(exit_code=0, output="ok\n", elapsed_seconds=2.0)

    for number, command in enumerate(("make quick", "make quick", "make verify")):
        _declare(tmp_path, command)
        check_publication_gate(
            tmp_path, "HEAD", runner=run, tree_of=lambda _r, _c, n=number: f"{n:040x}"
        )

    assert limits == [1800.0, 300.0, 1800.0]
