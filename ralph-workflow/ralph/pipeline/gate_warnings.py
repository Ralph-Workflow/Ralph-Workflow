from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from ralph.pipeline.gate_failure_lines import TIME_BUDGET_MARKER

if TYPE_CHECKING:
    from ralph.pipeline.publication_gate import PublicationGateResult


def warn_time_only(result: PublicationGateResult) -> None:
    markers = sorted(
        {match.group(0) for match in TIME_BUDGET_MARKER.finditer(result.failure_evidence)}
    )
    cause = (
        ", ".join(repr(marker) for marker in markers)
        if markers
        else f"{result.inconclusive_runs} inconclusive runs"
    )
    logger.warning(
        "Publication gate `{}` on tree {} failed on time only ({}), with no correctness "
        "failure; landing the commits with this time-only warning",
        result.command,
        result.tree_sha,
        cause,
    )


def warn_gate_failed(result: PublicationGateResult) -> None:
    logger.warning(
        "Publication gate `{}` {} on tree {} (exit {}, {:.0f}s, timed out: {}{}); the gate is "
        "advisory, so the commits land and {}",
        result.command,
        "failed on time only" if result.only_time_failed else "is red",
        result.tree_sha,
        result.exit_code,
        result.elapsed_seconds,
        result.timed_out,
        f", slowest steps: {result.slowest_steps}" if result.slowest_steps else "",
        "its declaration must be repaired"
        if result.invocation_error
        else _what_happens_next(result),
    )


def _what_happens_next(result: PublicationGateResult) -> str:
    if result.never_passed:
        return (
            "its failure is not sent back to development: this command has not passed in this checkout "
            "yet, so new failures cannot be told from old ones; planning is told"
        )
    earlier = "; also counts earlier Ralph runs" if result.route_backs else ""
    if result.routes_back_to_development:
        return (
            "its failure uses up a round only if it is handed to development "
            f"(round {result.route_backs + 1} of {result.most_rounds} since the last pass{earlier})"
        )
    if not result.passed_here:
        return (
            "its failure is not sent back to development again: this command has not passed in "
            "this checkout yet, only on an earlier commit in another worktree, and one round was "
            "used; planning is told"
        )
    told = "is too slow" if result.only_time_failed else "is red"
    return (
        f"the run moves on: all {result.most_rounds} rounds since the last pass are used up{earlier}, and "
        f"planning is told that the gate {told}"
    )


__all__ = ["warn_gate_failed", "warn_time_only"]
