from __future__ import annotations

from typing import TYPE_CHECKING, Final

from ralph.pipeline.cpu_pressure import shown_cpu_pressure
from ralph.pipeline.gate_killed_scenarios import killed_scenarios_fact

if TYPE_CHECKING:
    from ralph.pipeline.publication_gate import PublicationGateResult

CUT_OFF_STEP_RULE: Final[str] = (
    "Never repeat the full gate on an unchanged tree because steps were cut off, neither by script "
    "nor because the plan asks for a green run: with its full time limit, run each step that was "
    "cut off once on its own."
)
_AFTER_RUNNING_THEM_ALONE: Final[str] = (
    "If they pass alone but not together, find out what they compete for: memory, processor time "
    "or ports. Change code only if the cause lies in it: Ralph runs the full command again itself. "
    "If a step does not pass alone,"
)
UNPROVEN_FACT: Final[str] = (
    "It did not pass, and Ralph cannot tell from its output whether a check failed or the run "
    "only ended too early."
)


def _known_pass_seconds(result: PublicationGateResult) -> float:
    return result.pass_seconds if result.passed_here else 0.0


def points_to_a_hang(result: PublicationGateResult, *, passes_long: float) -> bool:
    known = _known_pass_seconds(result)
    if not result.timed_out or not 0 < known < result.elapsed_seconds:
        return False
    stopped_by_ralph = 0 < result.limit_seconds <= result.elapsed_seconds
    return stopped_by_ralph or result.elapsed_seconds >= passes_long * known


def hang_hint(result: PublicationGateResult) -> str:
    return (
        f" The gate's last passing run took {result.pass_seconds:.0f}s and no step is reported "
        "as failed, so a test may be hung or crash-looping: look in the output tail for the "
        "step that never finished, fix it, and give the suite a runner-level timeout that "
        "kills a hung test (testing-policy.md rule 8)."
    )


def time_facts(result: PublicationGateResult) -> str:
    facts: list[str] = []
    if result.reached_limit_seconds > 0:
        facts.append(f"Time limit reached: {result.reached_limit_seconds:.0f} s.")
    if _known_pass_seconds(result) > 0:
        facts.append(f"The last pass took {result.pass_seconds:.0f} s.")
    if result.cpu_pressure_percent is not None:
        facts.append(
            f"CPU pressure during this run: {shown_cpu_pressure(result.cpu_pressure_percent)}. "
            "For that share of the time some process on this machine had to wait for a free CPU, "
            "the gate's own processes included. The higher it is, the more of the lost time can "
            "come from other work on this machine and not from the code."
        )
    if result.steps_passed:
        facts.append(f"Steps that passed: {', '.join(result.steps_passed)}.")
    if result.steps_cut_off:
        facts.append(f"Steps cut off at their limit: {', '.join(result.steps_cut_off)}.")
    if result.slowest_steps:
        facts.append(f"Slowest steps: {result.slowest_steps}.")
    if result.unreported_steps:
        facts.append(
            f"No line with a result and a time from: {', '.join(result.unreported_steps)}. They "
            "had one in the last pass; now they may have been cut off, skipped, cached or timed "
            "out: look for them in the output."
        )
    if result.scenarios_ended_by_the_stop:
        facts.append(killed_scenarios_fact(result.scenarios_ended_by_the_stop))
    return "".join(f"\n{fact}" for fact in facts)


TOO_SLOW_TASK: Final[str] = (
    "It is too slow: no other failure was seen in its output, but a check that was cut off may "
    f"still hold one. {CUT_OFF_STEP_RULE} {_AFTER_RUNNING_THEM_ALONE} find out why the gate did "
    "not finish in time and make that step faster; do not raise a limit and do not drop a check."
)
UNPROVEN_TASK: Final[str] = (
    f"{UNPROVEN_FACT} {CUT_OFF_STEP_RULE} {_AFTER_RUNNING_THEM_ALONE} or if none was cut off, look in "
    "the output for a failed check and fix it, or find out why the command did not finish; do not "
    "raise a limit and do not drop a check."
)


def too_slow_notice(what_ran: str, details: str) -> str:
    return (
        "## THE VERIFY COMMAND IS TOO SLOW\n\n"
        f"{what_ran}. No other failure was seen in its output. The commits already landed and "
        "nothing is blocked. Plan making it faster as an early unit unless another unit already "
        f"covers it; do not raise a limit and do not drop a check.\n{details}"
    )


def unproven_notice(what_ran: str, details: str) -> str:
    return (
        "## THE RESULT OF THE VERIFY COMMAND IS UNPROVEN\n\n"
        f"{what_ran}. {UNPROVEN_FACT} The commits already landed and nothing is blocked. Plan finding "
        "out which it was as an early unit unless another unit already covers it; do not raise a "
        f"limit and do not drop a check.\n{details}"
    )


__all__ = [
    "CUT_OFF_STEP_RULE",
    "TOO_SLOW_TASK",
    "UNPROVEN_FACT",
    "UNPROVEN_TASK",
    "hang_hint",
    "points_to_a_hang",
    "time_facts",
    "too_slow_notice",
    "unproven_notice",
]
