from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git.changes_before_run import uncommitted_changes
from ralph.git.git_call_policy import GIT_FAILURES
from ralph.git.merge import is_ancestor
from ralph.git.operations import get_head_sha
from ralph.onboarding import PROMPT_FILE
from ralph.pipeline.auto_integrate_catchup import observe_branch_sha
from ralph.pipeline.auto_integrate_remote_sync import remote_target_name
from ralph.pipeline.gate_ending import GateEnding, ending_of
from ralph.pipeline.gate_failure_lines import failed_steps
from ralph.pipeline.landed_commit import remote_has_commit
from ralph.pipeline.publication_gate import (
    commit_tree,
    declared_publication_gate,
    last_publication_gate_result,
)
from ralph.program_name import started_program_name
from ralph.project_policy.markers import POLICY_OPEN_POINTS_REL_PATH
from ralph.project_policy.open_points import load as load_open_points
from ralph.prompts.last_cycle import LAST_CYCLE_PATH, last_analysis
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ralph.config.models import UnifiedConfig
    from ralph.pipeline.state import PipelineState
    from ralph.policy.models import PipelinePolicy

_SHOWN_STEPS: Final = 3
_STEP_CHARS: Final = 60
_SHOWN_FILES: Final = 3
_NO_ANALYSIS: Final = "Last analysis: none in this run."
_UNREADABLE: tuple[type[Exception], ...] = (
    *GIT_FAILURES,
    AttributeError,
    KeyError,
    TypeError,
    ValueError,
)


@dataclass(frozen=True)
class RunEnding:
    headline: str
    facts: tuple[str, ...]

    @property
    def lines(self) -> tuple[str, ...]:
        return (self.headline, *self.facts)


@dataclass(frozen=True)
class _Finding:
    fact: str
    left_open: str = ""
    unchecked: str = ""


def _cycles(state: PipelineState, policy: PipelinePolicy) -> _Finding | None:
    counter = next(
        (name for name, counter in policy.budget_counters.items() if counter.tracks_budget), None
    )
    if counter is None or not state.get_budget_cap(counter):
        return None
    asked = state.get_budget_cap(counter)
    done = min(state.get_outer_progress(counter), asked)
    return _Finding(f"Cycles done: {done} of {asked}.")


def _request(
    state: PipelineState, policy: PipelinePolicy, *, resumed_complete_run: bool
) -> _Finding | None:
    if resumed_complete_run:
        return _Finding(
            "Nothing was planned: this run was already complete, and `--resume` only commits and "
            "publishes what is left."
        )
    if any(timing.phase == policy.entry_phase for timing in state.phase_timings):
        return None
    return _Finding(
        f"{PROMPT_FILE} was not worked on: the first phase, {policy.entry_phase}, never ran.",
        f"{PROMPT_FILE} not worked on",
    )


def _publication(root: Path, state: PipelineState, config: UnifiedConfig) -> _Finding:
    head = get_head_sha(root)
    if not config.general.auto_integrate_enabled:
        return _Finding(f"Last commit: {head[:8]}. Publishing is turned off.")
    target = config.general.auto_integrate_target
    target_sha, was_read = observe_branch_sha(root, target)
    if not was_read:
        raise ValueError(f"the branch {target} could not be read")
    if target_sha is None:
        return _Finding(
            f"Not published: {head[:8]}. The target branch {target} does not exist.",
            f"target branch {target} missing",
        )
    if not is_ancestor(root, head, target):
        return _Finding(
            f"Not published: {head[:8]} is not on {target}.", f"last commit not on {target}"
        )
    rebase = state.rebase.model_copy(update={"last_target": target})
    on_remote = remote_has_commit(root, config, head, rebase)
    if on_remote is None:
        return _Finding(f"Published: {head[:8]} on {target}.")
    remote = remote_target_name(config)
    if on_remote:
        return _Finding(f"Published: {head[:8]} on {target} and on {remote}.")
    return _Finding(
        f"Not published: {head[:8]} is on {target}, but not on {remote}.",
        f"last commit not on {remote}",
    )


def _project_check(root: Path) -> _Finding | None:
    command = declared_publication_gate(root)
    if command is None:
        return _Finding("Project check: none is declared, so nothing was checked.")
    result = last_publication_gate_result(root)
    if result is None or result.command != command:
        return _Finding("Project check: not run on this commit.", "project check not run")
    ending = ending_of(result)
    if commit_tree(root, get_head_sha(root)) != result.tree_sha:
        return _Finding(
            f"Project check: not run on this commit. On an earlier state it ended: {ending}.",
            "project check not run",
        )
    if ending is GateEnding.PASSED:
        return _Finding("Project check: passed on this commit.")
    steps = [step[:_STEP_CHARS] for step in failed_steps(result.failure_evidence)]
    more = " and more" if len(steps) > _SHOWN_STEPS else ""
    failed = f" Failed: {'; '.join(steps[:_SHOWN_STEPS])}{more}." if steps else ""
    output = f" Output: {result.output_file}" if result.output_file else ""
    return _Finding(
        f"Project check: {ending} on this commit, exit {result.exit_code}.{failed}{output}",
        f"project check {ending}",
    )


def _analysis(root: Path, state: PipelineState) -> _Finding:
    analysis = last_analysis(FsWorkspace(root), run=state.run_id)
    if analysis is None:
        return _Finding(_NO_ANALYSIS)
    if not analysis.of_this_prompt:
        before = f" The one before it ended `{analysis.status}`." if analysis.status else ""
        return _Finding(
            f"Last analysis: none for the current {PROMPT_FILE}.{before}",
            f"no analysis for the current {PROMPT_FILE}",
        )
    place = f" at {analysis.commit[:8]}" if analysis.commit else ""
    said = [f"Last analysis: `{analysis.status}`{place}." if analysis.status else _NO_ANALYSIS]
    left_open: list[str] = []
    if analysis.status and not analysis.passed:
        left_open.append(f"last analysis `{analysis.status}`")
    if analysis.commits_after:
        said.append(f"Commits not analysed: {analysis.commits_after}.")
        left_open.append(f"commits not analysed: {analysis.commits_after}")
    if analysis.commits_let_through:
        said.append(
            "Commits of rounds too short for an analysis under the policy: "
            f"{analysis.commits_let_through}."
        )
    if analysis.round_cut:
        said.append("The last development round was cut off.")
        left_open.append("last development round cut off")
    if left_open:
        said.append(f"Report: {LAST_CYCLE_PATH}")
    return _Finding(" ".join(said), "; ".join(left_open))


def _some(paths: tuple[str, ...]) -> str:
    more = len(paths) - _SHOWN_FILES
    return ", ".join(paths[:_SHOWN_FILES]) + (f" and {more} more" if more > 0 else "")


def _checkout(root: Path) -> _Finding | None:
    changes = uncommitted_changes(root)
    said = [
        f"{text}: {_some(paths)}."
        for text, paths in (
            ("Uncommitted changes", changes.of_this_run),
            ("Uncommitted since before this run", changes.from_before),
        )
        if paths
    ]
    if not said:
        return None
    return _Finding(" ".join(said), "uncommitted changes" if changes.of_this_run else "")


def _policy_points(root: Path) -> _Finding | None:
    record = load_open_points(FsWorkspace(root))
    if not record.needs_review:
        return None
    return _Finding(
        f"Policy review: {record.summary}. Record: {POLICY_OPEN_POINTS_REL_PATH}",
        f"policy review {record.summary}",
    )


def _read(subject: str, reader: Callable[[], _Finding | None]) -> _Finding | None:
    try:
        return reader()
    except _UNREADABLE as exc:
        logger.warning("The {} could not be read for the end report: {}", subject, exc)
        return _Finding(f"The {subject} could not be read.", unchecked=subject)


def _headline(findings: list[_Finding]) -> str:
    left_open = "; ".join(finding.left_open for finding in findings if finding.left_open)
    unchecked = "; ".join(finding.unchecked for finding in findings if finding.unchecked)
    if not left_open and not unchecked:
        return "Pipeline completed successfully."
    ended = f"Pipeline completed with open work: {left_open}." if left_open else "Pipeline ended."
    return f"{ended} Could not be checked: {unchecked}." if unchecked else ended


def ending_of_run(
    root: Path,
    state: PipelineState,
    *,
    config: UnifiedConfig,
    policy: PipelinePolicy,
    resumed_complete_run: bool = False,
) -> RunEnding:
    read = (
        _read(
            "start of the run",
            lambda: _request(state, policy, resumed_complete_run=resumed_complete_run),
        ),
        _read("number of cycles", lambda: _cycles(state, policy)),
        _read("last commit", lambda: _publication(root, state, config)),
        _read("state of the checkout", lambda: _checkout(root)),
        _read("last project check", lambda: _project_check(root)),
        _read("last analysis", lambda: _analysis(root, state)),
        _read("state of the policy review", lambda: _policy_points(root)),
    )
    findings = [finding for finding in read if finding is not None]
    go_on = f"To go on, run `{started_program_name()}`. It plans new cycles from {PROMPT_FILE}."
    return RunEnding(_headline(findings), (*(finding.fact for finding in findings), go_on))


__all__ = ["RunEnding", "ending_of_run"]
