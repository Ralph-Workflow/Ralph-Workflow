from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from ralph.pipeline.gate_memory_facts import memory_notice

if TYPE_CHECKING:
    from ralph.pipeline.publication_gate import PublicationGateResult


def warn_gate_failed(result: PublicationGateResult) -> None:
    logger.warning(
        "Publication gate `{}` {} on tree {} (exit {}, {:.0f}s, timed out: {}{}); the gate is "
        "advisory, so the commits land and {}{}{}",
        result.command,
        _how_it_ended(result),
        result.tree_sha,
        result.exit_code,
        result.elapsed_seconds,
        result.timed_out,
        f", slowest steps: {result.slowest_steps}" if result.slowest_steps else "",
        "its declaration must be repaired"
        if result.invocation_error
        else _what_happens_next(result),
        f".{result.names_the_skill_update.removesuffix('.')}"
        if result.names_the_skill_update
        else "",
        f". {notice}" if (notice := memory_notice(result)) else "",
    )


def _how_it_ended(result: PublicationGateResult) -> str:
    if result.only_time_failed:
        return "is too slow"
    return "has no proven result" if result.unproven else "is red"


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
    return (
        f"the run moves on: all {result.most_rounds} rounds since the last pass are used up{earlier}, and "
        f"planning is told that the gate {_how_it_ended(result)}"
    )


def why_only_told(result: PublicationGateResult) -> str:
    if result.never_passed:
        return (
            "It has never passed in this checkout, so Ralph cannot tell new failures from old "
            "ones and sends none of them back to development, new ones included."
        )
    return (
        "It passed on an earlier commit in another worktree but never in this checkout. Its "
        "failure already went back to development once; until it passes here, none is sent "
        "back again, because this checkout itself may lack something."
    )


__all__ = ["warn_gate_failed", "why_only_told"]
