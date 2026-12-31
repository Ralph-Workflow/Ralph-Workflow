from __future__ import annotations

from typing import TYPE_CHECKING

from ralph.pipeline.cpu_pressure import shown_cpu_pressure

if TYPE_CHECKING:
    from ralph.pipeline.publication_gate import PublicationGateResult


def _known_pass_seconds(result: PublicationGateResult) -> float:
    return 0.0 if result.never_passed else result.pass_seconds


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
    if result.slowest_steps:
        facts.append(f"Slowest steps: {result.slowest_steps}.")
    if result.unreported_steps:
        facts.append(
            f"No line with a result and a time from: {', '.join(result.unreported_steps)}. They "
            "had one in the last pass; now they may have been cut off, skipped, cached or timed "
            "out: look for them in the output."
        )
    return "".join(f"\n{fact}" for fact in facts)


__all__ = ["hang_hint", "points_to_a_hang", "time_facts"]
