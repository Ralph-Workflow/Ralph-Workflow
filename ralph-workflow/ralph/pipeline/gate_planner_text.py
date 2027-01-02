from __future__ import annotations

from typing import TYPE_CHECKING, Final

from ralph.pipeline.gate_checked_commit import checked_state
from ralph.pipeline.gate_killed_scenarios import killed_scenarios_fact
from ralph.pipeline.gate_memory_facts import memory_notice
from ralph.pipeline.gate_time_facts import UNPROVEN_FACT, too_slow_notice, unproven_notice
from ralph.pipeline.gate_warnings import why_only_told
from ralph.project_policy.verify_command import GateNotice, review_of_asked_work

if TYPE_CHECKING:
    from ralph.pipeline.publication_gate import PublicationGateResult

__all__ = ["notice_from_another_state", "notice_of_a_pass", "planner_notice_of"]

_NO_MASS_CLEAN_UP: Final[str] = (
    "The failures may be older than this run, and other runs may see the same ones: plan no mass "
    "clean-up unless the request asks for it, and plan the repair of what this run's own work "
    "caused."
)


def planner_notice_of(result: PublicationGateResult) -> GateNotice:
    memory = memory_notice(result)
    return GateNotice(
        f"{_planner_text(result)}\n{memory}".rstrip(),
        f"{_how_to_review(result)} {memory}".rstrip(),
    )


def notice_from_another_state(result: PublicationGateResult, place: str, why: str) -> GateNotice:
    if _only_informs(result):
        return planner_notice_of(result)
    kind = " It only ran into its time limits." if result.only_time_failed else ""
    kind = f" {UNPROVEN_FACT}" if result.unproven else kind
    reason = f": {why}" if why else ""
    memory = memory_notice(result)
    return GateNotice(
        "## THE VERIFY COMMAND WAS RED ON ANOTHER STATE\n\n"
        f"`{result.command}` {result.verdict} when it last ran here, {place}.{kind} It was not "
        f"checked on the current state{reason}. The commits already landed and nothing is "
        "blocked. Check first: run the steps named here once on their own, and plan a repair "
        f"only for what still fails.\n{result.failure_lines}{result.output_location}"
        f"{result.failures_before}\n{memory}".rstrip(),
        review_of_asked_work("no unit checks whether these failures still occur"),
    )


def notice_of_a_pass(result: PublicationGateResult, passed: str, place: str) -> GateNotice:
    return GateNotice(
        "## THE VERIFY COMMAND PASSED ON THE CURRENT STATE\n\n"
        f"`{result.command}` {passed}. Its last run here {result.verdict} {place}. A pass is no "
        "proof that it passes again here, for example under more load. Ralph Workflow runs it "
        "again after the next landing: plan no repair for the older result.",
        "It is only information and asks for no unit: a plan without one is not incomplete "
        "because of it.",
    )


def _only_informs(result: PublicationGateResult) -> bool:
    waits_for_a_first_pass = not result.passed_here and result.route_backs >= result.most_rounds
    return waits_for_a_first_pass and not result.invocation_error


def _how_to_review(result: PublicationGateResult) -> str:
    if _only_informs(result):
        return (
            "It is only information and asks for no unit: a plan that leaves these failures "
            "alone is not incomplete because of them. A unit that repairs what this run's own "
            "work caused is not out of scope."
        )
    if result.only_time_failed:
        return review_of_asked_work("no unit covers making the command faster")
    if result.unproven:
        return review_of_asked_work("no unit covers finding out why the command did not pass")
    return review_of_asked_work("no unit covers the repair")


def _planner_text(result: PublicationGateResult) -> str:
    why = result.failure_lines
    state = checked_state(result.checked_commit, result.tree_sha)
    checked_tree = f"when it last ran here, on {state}"
    what_ran = f"`{result.command}` {result.verdict} {checked_tree}"
    details = f"{why}{_slow_steps(result)}{result.output_location}{result.failures_before}"
    if _only_informs(result):
        verdict = (
            f"ended without a result (exit {result.exit_code})"
            if result.inconclusive or (result.unproven and not result.timed_out)
            else result.verdict
        )
        return (
            "## THE VERIFY COMMAND HAS NOT PASSED HERE YET\n\n"
            f"`{result.command}` {verdict} {checked_tree}. {why_only_told(result)} "
            "The commits already landed and "
            f"nothing is blocked. {_NO_MASS_CLEAN_UP}\n{details}"
        )
    if result.only_time_failed:
        return too_slow_notice(what_ran, details)
    if result.unproven:
        return unproven_notice(what_ran, details)
    before = f"{result.failures_before}\n{_NO_MASS_CLEAN_UP}" if result.failures_before else ""
    before = f"{result.names_the_skill_update}{before}"
    return (
        "## THE VERIFY COMMAND IS RED\n\n"
        f"{what_ran}. The commits "
        "already landed and nothing is blocked. Plan the repair as an early unit unless "
        f"another unit already covers it.\n{why}{result.output_location}"
        f"{before}"
    )


def _slow_steps(result: PublicationGateResult) -> str:
    slowest = f"\nSlowest steps: {result.slowest_steps}." if result.slowest_steps else ""
    ended = killed_scenarios_fact(result.scenarios_ended_by_the_stop)
    return f"{slowest}\n{ended}".rstrip()
