from __future__ import annotations

import json
from functools import partial
from typing import TYPE_CHECKING

import pytest

from ralph.pipeline.publication_gate import (
    MAX_PUBLICATION_GATE_FAILURES,
    publication_gate_record_path,
    red_gate_planning_notice,
)
from ralph.policy.loader import cached_default_policy_bundle
from ralph.prompts.materialize import (
    PromptPhaseContext,
    PromptPhaseOptions,
    materialize_prompt_for_phase,
)
from ralph.prompts.types import SessionCapabilities, SessionDrain
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_POLICY = "docs/ralph-workflow-policy/verification-policy.md"
_COMMAND = "make verify"
_RUNNABLE = f"`{_COMMAND}`"
_BROKEN = "make verify (runs tools/check.sh .)"
_MOVED_ON = {"pass_command": _COMMAND, "route_backs": MAX_PUBLICATION_GATE_FAILURES}
_CURRENT_TREE = "e" * 40
_EARLIER = {"earlier_failures": "failed step: Style: Ruby"}

_ASKS = {
    "unrunnable": (_BROKEN, None, "THE PROJECT CHECK DID NOT RUN", "no unit repairs that line"),
    "red": (_RUNNABLE, _MOVED_ON, "THE VERIFY COMMAND IS RED", "no unit covers the repair"),
    "red-again": (
        _RUNNABLE,
        {**_MOVED_ON, **_EARLIER},
        "THE VERIFY COMMAND IS RED",
        "no unit covers the repair",
    ),
    "slow": (
        _RUNNABLE,
        {**_MOVED_ON, "timed_out": True, "only_time_failed": True},
        "THE VERIFY COMMAND IS TOO SLOW",
        "no unit covers making the command faster",
    ),
    "another-state": (
        _RUNNABLE,
        {**_MOVED_ON, "tree_sha": "a" * 40},
        "THE VERIFY COMMAND WAS RED ON ANOTHER STATE",
        "no unit checks whether these failures still occur",
    ),
}


@pytest.fixture(autouse=True)
def _known_current_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "ralph.prompts.materialize.red_gate_planning_notice",
        partial(red_gate_planning_notice, tree_of=lambda *_: _CURRENT_TREE),
    )


def _prompt(root: Path, phase: str, drain: SessionDrain) -> str:
    policy = cached_default_policy_bundle()
    workspace = FsWorkspace(root)
    workspace.write("PROMPT.md", "implement the feature")
    workspace.write(".agent/PLAN.md", "# Plan\n")
    workspace.write(".agent/artifacts/plan.md", "# Plan\n")
    path = materialize_prompt_for_phase(
        PromptPhaseContext(
            phase=phase,
            workspace=workspace,
            pipeline_policy=policy.pipeline,
            session_caps=SessionCapabilities.defaults_for_drain(drain),
            workspace_root=root,
        ),
        PromptPhaseOptions(artifacts_policy=policy.artifacts),
    )
    return workspace.read(path)


_PHASES = (("planning", SessionDrain.PLANNING), ("planning_analysis", SessionDrain.ANALYSIS))


def _set_gate(root: Path, declared: str, record: dict[str, object] | None) -> None:
    FsWorkspace(root).write(
        _POLICY, f"# Verification\n\nRALPH-FACT: authoritative_verify_command: {declared}\n"
    )
    path = publication_gate_record_path(root)
    path.unlink(missing_ok=True)
    if record is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    base = {
        "command": _COMMAND,
        "tree_sha": _CURRENT_TREE,
        "exit_code": 1,
        "timed_out": False,
        "output_tail": "[verify] FAILED: lint\n",
    }
    path.write_text(json.dumps({**base, **record}), encoding="utf-8")


def _notices(
    root: Path,
    declared: str,
    record: dict[str, object] | None,
    between: Callable[[], None] = lambda: None,
) -> tuple[str, str]:
    plain = [_prompt(root, phase, drain).rstrip() for phase, drain in _PHASES]
    _set_gate(root, declared, record)
    told = [_prompt(root, *_PHASES[0])]
    between()
    told.append(_prompt(root, *_PHASES[1]))
    assert all(new.startswith(old) for new, old in zip(told, plain, strict=True))
    planner, review = (new.removeprefix(old).strip() for new, old in zip(told, plain, strict=True))
    return planner, review


@pytest.mark.parametrize(("declared", "record", "heading", "missing"), _ASKS.values(), ids=_ASKS)
def test_the_review_knows_that_ralph_asked_for_the_work(
    tmp_path: Path, declared: str, record: dict[str, object] | None, heading: str, missing: str
) -> None:
    planner, review = _notices(tmp_path, declared, record)

    assert planner.startswith(f"## {heading}")
    assert review.startswith(planner)
    judged = review.removeprefix(planner)
    assert "Ralph Workflow itself gave the planner the notice above" in judged
    assert f"a plan in which {missing} is incomplete, so coverage is not met" in judged
    assert "A plan that does this work is not out of scope" in judged


def test_the_review_does_not_ask_for_work_ralph_did_not_ask_for(tmp_path: Path) -> None:
    planner, review = _notices(tmp_path, _RUNNABLE, {"pass_command": ""})

    assert planner.startswith("## THE VERIFY COMMAND HAS NOT PASSED HERE YET")
    assert review.startswith(planner)
    judged = review.removeprefix(planner)
    assert "only information and asks for no unit" in judged
    assert "is not incomplete because of them" in judged
    assert "coverage is not met" not in judged


def test_a_passing_run_of_the_command_does_not_refute_the_repair(tmp_path: Path) -> None:
    _planner, review = _notices(tmp_path, _BROKEN, None)

    assert f"{_POLICY}:3: `{_BROKEN}` is not a shell command" in review
    assert "a passing run of that command does not refute the unit" in review


@pytest.mark.parametrize("record", [None, {"pass_command": _COMMAND, "exit_code": 0}])
def test_without_a_gate_notice_neither_prompt_changes(
    tmp_path: Path, record: dict[str, object] | None
) -> None:
    assert _notices(tmp_path, _RUNNABLE, record) == ("", "")


def test_the_review_reads_the_planners_notice_when_the_branch_has_moved_on(tmp_path: Path) -> None:
    planner, review = _notices(
        tmp_path, _RUNNABLE, _MOVED_ON, lambda: _set_gate(tmp_path, _RUNNABLE, None)
    )

    assert planner.startswith("## THE VERIFY COMMAND IS RED")
    assert review.startswith(planner)


def test_the_review_hears_nothing_the_planner_was_not_told(tmp_path: Path) -> None:
    assert _notices(
        tmp_path, _RUNNABLE, None, lambda: _set_gate(tmp_path, _RUNNABLE, _MOVED_ON)
    ) == ("", "")


def test_a_new_planning_replaces_the_notice_of_the_one_before(tmp_path: Path) -> None:
    _notices(tmp_path, _RUNNABLE, _MOVED_ON)
    assert "THE VERIFY COMMAND IS RED" in _prompt(tmp_path, *_PHASES[1])

    _set_gate(tmp_path, _RUNNABLE, None)
    _prompt(tmp_path, *_PHASES[0])

    assert "THE VERIFY COMMAND IS RED" not in _prompt(tmp_path, *_PHASES[1])


def test_a_notice_for_another_request_is_not_shown(tmp_path: Path) -> None:
    _planner, review = _notices(tmp_path, _RUNNABLE, _MOVED_ON)
    record = tmp_path / ".agent/tmp/planner_gate_notice.json"
    record.write_text(
        json.dumps({**json.loads(record.read_text(encoding="utf-8")), "request": "f" * 64}),
        encoding="utf-8",
    )

    assert "THE VERIFY COMMAND IS RED" in review
    assert "THE VERIFY COMMAND IS RED" not in _prompt(tmp_path, *_PHASES[1])


@pytest.mark.parametrize("kept", [b"\xff\xfe", b"[]", b'{"request": 1}', None])
def test_a_missing_or_unreadable_notice_does_not_stop_the_review(
    tmp_path: Path, kept: bytes | None
) -> None:
    _notices(tmp_path, _RUNNABLE, _MOVED_ON)
    record = tmp_path / ".agent/tmp/planner_gate_notice.json"
    record.unlink()
    if kept is not None:
        record.write_bytes(kept)

    assert "THE VERIFY COMMAND IS RED" not in _prompt(tmp_path, *_PHASES[1])
