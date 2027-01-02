from __future__ import annotations

import time
from typing import TYPE_CHECKING, Final

from ralph.pipeline.gate_memory_facts import memory_notice
from ralph.pipeline.gate_time_facts import CUT_OFF_STEP_RULE, UNPROVEN_FACT, time_facts
from ralph.pipeline.gate_time_limit import stopped_from_outside
from ralph.pipeline.publication_gate import (
    checkout_holds_tree,
    declared_publication_gate,
    last_publication_gate_result,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ralph.pipeline.publication_gate import PublicationGateResult, TreeCheck

_HEADING: Final[str] = "## RALPH'S OWN RUN OF THE PROJECT CHECK\n"
_WHEN_GREEN: Final[str] = (
    "This is evidence that the check passes on this tree; it does not show that the request is "
    "done. Do not repeat the full command: test what it does not cover, and run single steps of "
    "it if you doubt them. If a repeat of yours is cut off by a time limit, that alone is no "
    "reason for request_changes; a failed assertion still is."
)
_WHEN_RED: Final[str] = (
    "You need not repeat the full command on this tree; if you doubt something, run single steps "
    "of it."
)
_FIRST_RUNS: Final[str] = "The command has not passed in this checkout before."
_ONLY_TIME: Final[str] = (
    "Only a time limit was seen: this is neither a pass nor a failed check, and a check that was "
    "cut off may still hold a failure."
)


def _is_about_the_checkout(
    root: Path, result: PublicationGateResult, command: str, holds_tree: TreeCheck
) -> bool:
    return (
        result.checked_exact_tree
        and result.command == command
        and not result.inconclusive
        and not result.invocation_error
        and holds_tree(root, result.tree_sha)
    )


def _when(result: PublicationGateResult, now: float) -> str:
    if not 0 < result.finished_at <= now:
        return ""
    return f", {(now - result.finished_at) / 60:.0f} min before this prompt was written"


def _verdict(result: PublicationGateResult) -> str:
    if result.passed:
        return "passed"
    if not result.only_time_failed and not result.unproven:
        return "failed"
    ended_early = result.timed_out or stopped_from_outside(result.exit_code)
    return "did not finish" if result.only_time_failed or ended_early else "did not pass"


def _what_it_showed(result: PublicationGateResult) -> list[str]:
    if result.passed:
        return [_WHEN_GREEN]
    facts = [
        time_facts(result).lstrip(),
        memory_notice(result),
        _FIRST_RUNS if result.never_passed else "",
    ]
    if result.only_time_failed or result.unproven:
        return [
            _ONLY_TIME if result.only_time_failed else UNPROVEN_FACT,
            *facts,
            CUT_OFF_STEP_RULE if result.steps_cut_off else "",
        ]
    return [result.open_failures, *facts, _WHEN_RED]


def gate_notice_for_analysis(
    root: Path,
    *,
    holds_tree: TreeCheck = checkout_holds_tree,
    now: Callable[[], float] = time.time,
) -> str:
    result = last_publication_gate_result(root)
    command = declared_publication_gate(root)
    if result is None or command is None:
        return ""
    if not _is_about_the_checkout(root, result, command, holds_tree):
        return (
            f"{_HEADING}\nRalph has no confirmed result of the project check `{command}` for the "
            "exact tree you review."
        )
    commit = f" (commit {result.checked_commit})" if result.checked_commit else ""
    lines = [
        f"Ralph ran `{command}` itself on tree {result.tree_sha[:12]}, exactly the one you "
        f"review{commit}. It {_verdict(result)} (exit code {result.exit_code}) in "
        f"{result.elapsed_seconds:.0f} s{_when(result, now())}.",
        *_what_it_showed(result),
        f"Complete output: `{result.output_file}`" if result.output_file else "",
    ]
    return "\n".join([_HEADING, *(line for line in lines if line)])


__all__ = ["gate_notice_for_analysis"]
