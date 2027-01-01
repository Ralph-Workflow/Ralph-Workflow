from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.checked_accessors import as_bool, as_int, as_mapping, as_str
from ralph.failure_digest import without_passing_reports
from ralph.git.git_call_policy import GIT_FAILURES
from ralph.git.operations import has_uncommitted_changes
from ralph.git.subprocess_runner import GitRunOptions, run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import atomic_write_text_if_changed
from ralph.pipeline.cpu_pressure import shown_cpu_pressure
from ralph.pipeline.events.publication_gate_failed_event import PublicationGateFailed
from ralph.pipeline.gate_declaration import GateDeclaration
from ralph.pipeline.gate_ending import ending_of
from ralph.pipeline.gate_execution import GateRunner, checkout_lease, run_declared_gate
from ralph.pipeline.gate_failure_lines import (
    CANCELLED_MARKER,
    TIME_BUDGET_MARKER,
    excerpt_of_failures,
    failed_steps,
    may_show_a_failure,
    shows_correctness_failure,
    why_it_never_started,
)
from ralph.pipeline.gate_fallout import digest_with_fallout
from ralph.pipeline.gate_killed_scenarios import (
    killed_scenarios_fact,
    without_killed_scenarios,
)
from ralph.pipeline.gate_loop_phase import (
    GATE_FEEDBACK_START,
    publication_gate_loop_phase,
    replace_gate_feedback,
    take_back_gate_feedback,
    write_loop_feedback,
)
from ralph.pipeline.gate_memory_facts import memory_notice
from ralph.pipeline.gate_output import keep_gate_output, readable_gate_output
from ralph.pipeline.gate_passes import note_gate_pass, passed_on_an_ancestor
from ralph.pipeline.gate_time_facts import (
    TOO_SLOW_TASK,
    UNPROVEN_TASK,
    hang_hint,
    points_to_a_hang,
    time_facts,
    too_slow_notice,
    unproven_notice,
)
from ralph.pipeline.gate_time_limit import (
    comparable_steps,
    failed_on_time_only,
    limit_that_ended,
    reported_steps,
    slowest_steps,
    steps_that_failed,
    steps_that_passed,
    stopped_from_outside,
    telling_lines,
    unreported_steps,
)
from ralph.pipeline.gate_warnings import warn_gate_failed, why_only_told
from ralph.pipeline.memory_stall import MemoryStall
from ralph.pipeline.own_skill_commit import (
    SKILL_UPDATE_IS_AMONG_THE_CHANGES,
    still_contains_unchecked_skill_commit,
)
from ralph.pipeline.planner_gate_notice import remember_planner_notice
from ralph.pipeline.publication_block import PublicationBlock
from ralph.pipeline.publication_gate_run import PublicationGateRun
from ralph.project_policy.verify_command import (
    GateNotice,
    declared_verify_command,
    review_of_asked_work,
    unrunnable_command_notice,
)
from ralph.verify_budget import contended_step_timeout, host_load_share

if TYPE_CHECKING:
    from ralph.policy.models import PipelinePolicy

PUBLICATION_GATE_TIMEOUT_SECONDS: Final[float] = 1800.0
MIN_PUBLICATION_GATE_TIMEOUT_SECONDS: Final[float] = 300.0
PASS_TIME_TIMEOUT_MULTIPLIER: Final[float] = 10.0
MAX_PUBLICATION_GATE_FAILURES: Final[int] = 5
MAX_FAILURES_SENT_BACK_WITHOUT_OWN_PASS: Final[int] = 1
MAX_INCONCLUSIVE_GATE_RUNS: Final[int] = 3
_RECORD_PATH: Final[str] = ".agent/publication_gate.json"
_OUTPUT_TAIL_CHARS: Final[int] = 6000
_TREE_LOOKUP_TIMEOUT_SECONDS: Final[float] = 30.0
_NO_SLOT_EXIT_CODE: Final[int] = -1
_INVOCATION_EXIT_CODE: Final[int] = 2
_NOTICE_LINES: Final[int] = 3
_NOTICE_LINE_CHARS: Final[int] = 200
_NO_MASS_CLEAN_UP: Final[str] = (
    "The failures may be older than this run, and other runs may see the same ones: plan no mass "
    "clean-up unless the request asks for it, and plan the repair of what this run's own work "
    "caused."
)


@dataclass(frozen=True)
class PublicationGateResult:
    command: str
    tree_sha: str
    exit_code: int
    timed_out: bool
    output_tail: str
    consecutive_failures: int = 0
    route_backs: int = 0
    inconclusive_runs: int = 0
    invocation_error: str = ""
    failure_digest: str = ""
    failure_excerpt: str = ""
    output_file: str = ""
    pass_seconds: float = 0.0
    pass_command: str = ""
    passed_on_ancestor: bool = False
    elapsed_seconds: float = 0.0
    limit_seconds: float = 0.0
    only_time_failed: bool = False
    slowest_steps: str = ""
    cpu_pressure_percent: float | None = None
    memory_stall: MemoryStall | None = None
    earlier_failures: str = ""
    pass_steps: tuple[str, ...] = ()
    unreported_steps: tuple[str, ...] = ()
    reached_limit_seconds: float = 0.0
    unproven: bool = False
    steps_passed: tuple[str, ...] = ()
    steps_cut_off: tuple[str, ...] = ()
    scenarios_ended_by_the_stop: int = 0
    told_development: bool = False
    skill_update_unchecked: bool = False
    finished_at: float = field(default=0.0, compare=False)
    checked_exact_tree: bool = False
    has_run: bool = True

    @property
    def failure_evidence(self) -> str:
        return f"{self.failure_digest}\n{self.output_tail}"

    @property
    def passed(self) -> bool:
        return self.exit_code == 0 and not self.timed_out

    @property
    def inconclusive(self) -> bool:
        return 0 < self.inconclusive_runs < MAX_INCONCLUSIVE_GATE_RUNS

    @property
    def block(self) -> PublicationBlock | None:
        if self.passed:
            return None
        return PublicationBlock.GATE_TIMED_OUT if self.timed_out else PublicationBlock.GATE_FAILED

    @property
    def has_rounds_left(self) -> bool:
        return (
            self.block is not None
            and not self.inconclusive
            and not self.invocation_error
            and self.route_backs < self.most_rounds
        )

    @property
    def awaits_repeat(self) -> bool:
        return self.told_development and (
            self.only_time_failed or self.unproven or self.inconclusive
        )

    @property
    def routes_back_to_development(self) -> bool:
        return self.has_rounds_left and not self.awaits_repeat

    @property
    def passed_here(self) -> bool:
        return self.pass_command == self.command

    @property
    def never_passed(self) -> bool:
        return not self.passed_here and not self.passed_on_ancestor

    @property
    def most_rounds(self) -> int:
        if self.passed_here:
            return MAX_PUBLICATION_GATE_FAILURES
        return MAX_FAILURES_SENT_BACK_WITHOUT_OWN_PASS if self.passed_on_ancestor else 0

    def sent_back(self) -> PublicationGateResult:
        return replace(self, route_backs=self.route_backs + 1, told_development=True)

    def feedback(self) -> str:
        summary = (
            f"Failure summary:\n{self.failure_digest}"
            if self.failure_digest
            else f"No failure lines were found in the gate output (exit {self.exit_code}); "
            "read the output tail for the cause."
        )
        excerpt = (
            f"\n\nLines around the failure:\n{self.failure_excerpt}" if self.failure_excerpt else ""
        )
        if self.only_time_failed or self.unproven:
            summary = f"{self._round}{time_facts(self)}\n{summary}"
        elif self.timed_out:
            summary = f"{time_facts(self).lstrip()}\n{summary}".lstrip()
        steps = failed_steps(self.failure_evidence)
        named = f" Failed steps named in the output: {', '.join(steps)}." if steps else ""
        task = (
            TOO_SLOW_TASK
            if self.only_time_failed
            else UNPROVEN_TASK
            if self.unproven
            else "Fix the failures below so the gate passes."
            if not self.timed_out or shows_correctness_failure(self.failure_evidence)
            else "Find out from the output why the gate did not finish in time, and fix that."
        )
        memory = memory_notice(self)
        memory = f"\n{memory}" if memory else ""
        return (
            f"{GATE_FEEDBACK_START}{self.command}` {self._verdict} on tree {self.tree_sha}; the "
            f"run's commits already landed. {task}{self._newer_than_a_pass}"
            f"{self.names_the_skill_update}{named}"
            f"{self._hang_hint}{memory}\n"
            f"{summary}{excerpt}{self._output_location}\n\nOutput tail:\n{self.output_tail}"
        )

    @property
    def _newer_than_a_pass(self) -> str:
        if self.passed_here or not self.passed_on_ancestor:
            return ""
        return (
            " The command has not passed in this checkout yet, but it passed on an earlier commit "
            "in another worktree, so either the commits since then broke it or this checkout "
            "lacks something, such as an installed package."
        )

    @property
    def names_the_skill_update(self) -> str:
        return SKILL_UPDATE_IS_AMONG_THE_CHANGES if self.skill_update_unchecked else ""

    def planning_notice(self) -> GateNotice:
        memory = memory_notice(self)
        return GateNotice(
            f"{self._planner_text}\n{memory}".rstrip(), f"{self._how_to_review} {memory}".rstrip()
        )

    @property
    def _only_informs(self) -> bool:
        waits_for_a_first_pass = not self.passed_here and self.route_backs >= self.most_rounds
        return waits_for_a_first_pass and not self.invocation_error

    @property
    def _how_to_review(self) -> str:
        if self._only_informs:
            return (
                "It is only information and asks for no unit: a plan that leaves these failures "
                "alone is not incomplete because of them. A unit that repairs what this run's own "
                "work caused is not out of scope."
            )
        if self.only_time_failed:
            return review_of_asked_work("no unit covers making the command faster")
        if self.unproven:
            return review_of_asked_work("no unit covers finding out why the command did not pass")
        return review_of_asked_work("no unit covers the repair")

    @property
    def _planner_text(self) -> str:
        why = self._failure_lines
        what_ran = f"`{self.command}` {self._verdict} {self._checked_tree}"
        if self._only_informs:
            verdict = (
                f"ended without a result (exit {self.exit_code})"
                if self.inconclusive or (self.unproven and not self.timed_out)
                else self._verdict
            )
            return (
                "## THE VERIFY COMMAND HAS NOT PASSED HERE YET\n\n"
                f"`{self.command}` {verdict} {self._checked_tree}. {why_only_told(self)} "
                "The commits already landed and "
                f"nothing is blocked. {_NO_MASS_CLEAN_UP}\n{why}{self._slow_steps}"
                f"{self._output_location}{self._failures_before}"
            )
        if self.only_time_failed:
            return too_slow_notice(
                what_ran, f"{why}{self._slow_steps}{self._output_location}{self._failures_before}"
            )
        if self.unproven:
            return unproven_notice(
                what_ran, f"{why}{self._slow_steps}{self._output_location}{self._failures_before}"
            )
        before = f"{self._failures_before}\n{_NO_MASS_CLEAN_UP}" if self._failures_before else ""
        before = f"{self.names_the_skill_update}{before}"
        return (
            "## THE VERIFY COMMAND IS RED\n\n"
            f"`{self.command}` {self._verdict} {self._checked_tree}. The commits "
            "already landed and nothing is blocked. Plan the repair as an early unit unless "
            f"another unit already covers it.\n{why}{self._output_location}"
            f"{before}"
        )

    @property
    def _failure_lines(self) -> str:
        steps = failed_steps(self.failure_evidence)
        lines = [f"failed step: {step}" for step in steps]
        if not lines:
            lines = [self.invocation_error] if self.invocation_error else []
            lines += self.failure_digest.splitlines()
        shown = [f"- {line[:_NOTICE_LINE_CHARS]}" for line in lines[:_NOTICE_LINES]]
        return "\n".join(shown) or "- the output names no failure line"

    @property
    def _shows_failed_checks(self) -> bool:
        return (
            self.block is not None
            and not self.inconclusive
            and not self.invocation_error
            and not self.only_time_failed
            and not self.unproven
        )

    @property
    def open_failures(self) -> str:
        return self._failure_lines if self._shows_failed_checks else self.earlier_failures

    @property
    def _failures_before(self) -> str:
        if self._shows_failed_checks or not self.earlier_failures:
            return ""
        return f"\nThe last run that showed failed checks named:\n{self.earlier_failures}"

    @property
    def _checked_tree(self) -> str:
        return f"when it last ran here, on tree {self.tree_sha[:12]}"

    @property
    def _round(self) -> str:
        left = self.most_rounds - self.route_backs - 1
        return (
            f"This is round {self.route_backs + 1} of {self.most_rounds} since the "
            f"gate last passed, whatever failed in them; {left} more can follow before the run "
            "moves on without a passing gate."
        )

    @property
    def _slow_steps(self) -> str:
        slowest = f"\nSlowest steps: {self.slowest_steps}." if self.slowest_steps else ""
        ended = killed_scenarios_fact(self.scenarios_ended_by_the_stop)
        return f"{slowest}\n{ended}".rstrip()

    @property
    def _output_location(self) -> str:
        return f"\nComplete output: `{self.output_file}`" if self.output_file else ""

    @property
    def _verdict(self) -> str:
        if not self.timed_out:
            return f"failed (exit {self.exit_code})"
        if self.elapsed_seconds <= 0 or self.limit_seconds <= 0:
            return f"timed out (exit {self.exit_code})"
        if self.elapsed_seconds >= self.limit_seconds:
            return (
                f"was stopped by Ralph's limit of {self.limit_seconds:.0f}s "
                f"after {self.elapsed_seconds:.0f}s"
            )
        return (
            f"ended with exit {self.exit_code} after {self.elapsed_seconds:.0f}s, the usual exit "
            "code of a time limit set inside the command itself (Ralph's limit of "
            f"{self.limit_seconds:.0f}s was not reached)"
        )

    @property
    def _hang_hint(self) -> str:
        if (
            failed_steps(self.failure_evidence)
            or shows_correctness_failure(self.failure_evidence)
            or not points_to_a_hang(self, passes_long=PASS_TIME_TIMEOUT_MULTIPLIER)
        ):
            return ""
        return hang_hint(self)


TreeCheck = Callable[[Path, str], bool]
TreeLookup = Callable[[Path, str], str]


def publication_gate_record_path(root: Path) -> Path:
    return root / _RECORD_PATH


def resolve_publication_gate(root: Path) -> GateDeclaration | None:
    return declared_verify_command(root)


def declared_publication_gate(root: Path) -> str | None:
    declaration = resolve_publication_gate(root)
    return declaration.gate_key if declaration is not None else None


def _tree_of(root: Path, commit: str) -> str:
    result = run_git(
        ("rev-parse", "--verify", f"{commit}^{{tree}}"),
        cwd=root,
        label="publication-gate-tree",
        options=GitRunOptions(timeout=_TREE_LOOKUP_TIMEOUT_SECONDS),
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def _load_record(root: Path) -> PublicationGateResult | None:
    try:
        raw: object = json.loads(publication_gate_record_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    try:
        fields = as_mapping(raw, field="publication gate record")
        output_tail = fields["output_tail"]
        invocation_error = fields.get("invocation_error", "")
        digest = fields.get("failure_digest", "")
        excerpt = fields.get("failure_excerpt", "")
        output_file = fields.get("output_file", "")
        slowest = fields.get("slowest_steps", "")
        pressure = fields.get("cpu_pressure_percent")
        if (
            not isinstance(output_tail, str)
            or not isinstance(invocation_error, str)
            or not isinstance(digest, str)
            or not isinstance(excerpt, str)
            or not isinstance(output_file, str)
            or not isinstance(slowest, str)
        ):
            return None
        command = as_str(fields["command"], field="command")
        pass_seconds = _as_seconds(fields.get("pass_seconds", 0.0))
        pass_command = str(fields.get("pass_command", command))
        if not pass_command and pass_seconds > 0:
            pass_command = command
        return PublicationGateResult(
            command=command,
            tree_sha=as_str(fields["tree_sha"], field="tree_sha"),
            exit_code=as_int(fields["exit_code"], field="exit_code"),
            timed_out=as_bool(fields["timed_out"], field="timed_out"),
            output_tail=output_tail,
            consecutive_failures=as_int(
                fields.get("consecutive_failures", 0), field="consecutive_failures"
            ),
            route_backs=as_int(fields.get("route_backs", 0), field="route_backs")
            + as_int(fields.get("time_rounds", 0), field="time_rounds"),
            inconclusive_runs=as_int(fields.get("inconclusive_runs", 0), field="inconclusive_runs"),
            invocation_error=invocation_error,
            failure_digest=digest,
            failure_excerpt=excerpt,
            output_file=output_file,
            pass_seconds=pass_seconds,
            pass_command=pass_command,
            passed_on_ancestor=as_bool(
                fields.get("passed_on_ancestor", False), field="passed_on_ancestor"
            ),
            elapsed_seconds=_as_seconds(fields.get("elapsed_seconds", 0.0)),
            finished_at=_as_seconds(fields.get("finished_at", 0.0)),
            checked_exact_tree=fields.get("checked_exact_tree") is True,
            limit_seconds=_as_seconds(fields.get("limit_seconds", 0.0)),
            only_time_failed=as_bool(
                fields.get("only_time_failed", False), field="only_time_failed"
            ),
            slowest_steps=slowest,
            cpu_pressure_percent=None if pressure is None else _as_seconds(pressure),
            memory_stall=_as_memory_stall(fields.get("memory_stall")),
            earlier_failures=str(fields.get("earlier_failures", "")),
            pass_steps=_as_names(fields.get("pass_steps")),
            unreported_steps=_as_names(fields.get("unreported_steps")),
            reached_limit_seconds=_as_seconds(fields.get("reached_limit_seconds", 0.0)),
            unproven=fields.get("unproven") is True or fields.get("time_only") is True,
            steps_passed=_as_names(fields.get("steps_passed")),
            steps_cut_off=_as_names(fields.get("steps_cut_off")),
            scenarios_ended_by_the_stop=as_int(
                fields.get("scenarios_ended_by_the_stop", 0), field="scenarios_ended_by_the_stop"
            ),
            told_development=fields.get("told_development") is True,
            skill_update_unchecked=fields.get("skill_update_unchecked") is True,
        )
    except (KeyError, TypeError, ValueError):
        return None


def _save_record(root: Path, result: PublicationGateResult) -> None:
    destination = publication_gate_record_path(root)
    destination.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text_if_changed(
        DEFAULT_FILE_BACKEND,
        destination,
        json.dumps(
            _record_payload(result),
            sort_keys=True,
        ),
        tmp_path=destination.with_suffix(".tmp"),
    )


def _record_payload(result: PublicationGateResult) -> dict[str, object]:
    return {
        "command": result.command,
        "tree_sha": result.tree_sha,
        "exit_code": result.exit_code,
        "timed_out": result.timed_out,
        "output_tail": result.output_tail,
        "consecutive_failures": result.consecutive_failures,
        "route_backs": result.route_backs,
        "inconclusive_runs": result.inconclusive_runs,
        "invocation_error": result.invocation_error,
        "failure_digest": result.failure_digest,
        "failure_excerpt": result.failure_excerpt,
        "output_file": result.output_file,
        "pass_seconds": result.pass_seconds,
        "pass_command": result.pass_command,
        "passed_on_ancestor": result.passed_on_ancestor,
        "elapsed_seconds": result.elapsed_seconds,
        "finished_at": result.finished_at,
        "checked_exact_tree": result.checked_exact_tree,
        "limit_seconds": result.limit_seconds,
        "only_time_failed": result.only_time_failed,
        "slowest_steps": result.slowest_steps,
        "cpu_pressure_percent": result.cpu_pressure_percent,
        "memory_stall": None
        if result.memory_stall is None
        else _stall_payload(result.memory_stall),
        "earlier_failures": result.earlier_failures,
        "pass_steps": list(result.pass_steps),
        "unreported_steps": list(result.unreported_steps),
        "reached_limit_seconds": result.reached_limit_seconds,
        "unproven": result.unproven,
        "steps_passed": list(result.steps_passed),
        "steps_cut_off": list(result.steps_cut_off),
        "scenarios_ended_by_the_stop": result.scenarios_ended_by_the_stop,
        "told_development": result.told_development,
        "skill_update_unchecked": result.skill_update_unchecked,
    }


def _stall_payload(stall: MemoryStall) -> dict[str, object]:
    return {
        "seconds": stall.seconds,
        "limit_bytes": stall.limit_bytes,
        "limit_file": stall.limit_file,
    }


def _as_memory_stall(value: object) -> MemoryStall | None:
    if value is None:
        return None
    fields = as_mapping(value, field="memory_stall")
    return MemoryStall(
        seconds=_as_seconds(fields["seconds"]),
        limit_bytes=as_int(fields["limit_bytes"], field="limit_bytes"),
        limit_file=as_str(fields["limit_file"], field="limit_file"),
    )


def _as_names(value: object) -> tuple[str, ...]:
    return tuple(map(str, value)) if isinstance(value, list) else ()


def _as_seconds(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return max(0.0, float(value))


def gate_timeout_seconds(
    previous: PublicationGateResult | None, *, load_share: float = 0.0
) -> float:
    if previous is None or previous.pass_seconds <= 0:
        return PUBLICATION_GATE_TIMEOUT_SECONDS
    scaled = max(
        MIN_PUBLICATION_GATE_TIMEOUT_SECONDS,
        previous.pass_seconds * PASS_TIME_TIMEOUT_MULTIPLIER,
    )
    return min(PUBLICATION_GATE_TIMEOUT_SECONDS, contended_step_timeout(scaled, load_share))


def _gate_host_load(load_share: float | None, runner: GateRunner | None) -> float:
    if load_share is not None:
        return load_share
    return host_load_share() if runner is None else 0.0


def check_publication_gate(
    root: Path,
    feature_sha: str,
    *,
    timeout_seconds: float | None = None,
    runner: GateRunner | None = None,
    tree_of: TreeLookup | None = None,
    load_share: float | None = None,
    holds_tree: TreeCheck | None = None,
) -> PublicationGateResult | None:
    declaration = resolve_publication_gate(root)
    if declaration is None:
        return None
    command = declaration.gate_key
    tree_sha = (tree_of or _tree_of)(root, feature_sha)
    previous = _load_record(root)
    if (
        previous is not None
        and tree_sha
        and previous.tree_sha == tree_sha
        and previous.command == command
        and not previous.inconclusive
        and not previous.awaits_repeat
    ):
        return previous
    if declaration.command is None:
        return _record_misconfigured_gate(root, declaration, tree_sha)
    if previous is not None and previous.command != command:
        previous = _without_counts(previous)
    if timeout_seconds is None:
        timeout_seconds = gate_timeout_seconds(
            previous, load_share=_gate_host_load(load_share, runner)
        )
    logger.info(
        "Running the publication gate `{}` on tree {} (time limit: {:.0f}s)",
        command,
        tree_sha,
        timeout_seconds,
    )
    holds_tree = holds_tree or checkout_holds_tree
    exact_before = holds_tree(root, tree_sha)
    with checkout_lease(root):
        run = run_declared_gate(command, root, timeout_seconds, runner)
    if run is None:
        logger.warning(
            "Publication gate `{}` did not run on tree {}: no host-wide slot became free in time",
            command,
            tree_sha,
        )
        return replace(
            PublicationGateResult(
                command=command,
                tree_sha=tree_sha,
                exit_code=_NO_SLOT_EXIT_CODE,
                timed_out=False,
                output_tail="no host-wide publication gate slot became free in time",
                has_run=False,
            ),
            route_backs=_route_backs_of(previous),
            inconclusive_runs=1,
            pass_command=_pass_command_of(previous, command),
        )
    run = replace(run, output=readable_gate_output(run.output))
    invocation_error = "" if run.timed_out else why_it_never_started(run.exit_code, run.output)
    if invocation_error:
        logger.error(
            "Publication gate `{}` declared at {} could not run: {}; this is a policy error, "
            "not a code failure",
            command,
            declaration.source,
            invocation_error,
        )
    report = without_passing_reports(run.output)
    result = PublicationGateResult(
        command=command,
        tree_sha=tree_sha,
        exit_code=run.exit_code,
        timed_out=run.timed_out,
        output_tail=run.output[-_OUTPUT_TAIL_CHARS:],
        failure_digest=digest_with_fallout(report) if run.exit_code != 0 or run.timed_out else "",
        failure_excerpt=excerpt_of_failures(report) if run.exit_code != 0 else "",
        output_file=keep_gate_output(
            root,
            f"Publication gate `{command}` on tree {tree_sha}, exit {run.exit_code}",
            run.output,
        ),
        elapsed_seconds=run.elapsed_seconds,
        finished_at=time.time(),
        checked_exact_tree=exact_before and holds_tree(root, tree_sha),
        limit_seconds=timeout_seconds,
        cpu_pressure_percent=run.cpu_pressure_percent,
        memory_stall=run.memory_stall,
    )
    logger.info(
        "Publication gate ended with exit {} after {:.0f}s at {} CPU pressure",
        result.exit_code,
        result.elapsed_seconds,
        shown_cpu_pressure(result.cpu_pressure_percent),
    )
    timed_pass = result.passed and run.elapsed_seconds > 0
    result = replace(
        result,
        pass_seconds=(
            run.elapsed_seconds
            if timed_pass
            else (previous.pass_seconds if previous is not None else 0.0)
        ),
        pass_command=command if result.passed else _pass_command_of(previous, command),
        pass_steps=(
            comparable_steps(run.output.splitlines())
            if result.passed
            else (previous.pass_steps if previous is not None else ())
        ),
        earlier_failures=(
            previous.open_failures
            if previous is not None and previous.command == command and not result.passed
            else ""
        ),
    )
    if result.passed:
        note_gate_pass(root, feature_sha, command)
    elif not result.passed_here:
        result = replace(
            result, passed_on_ancestor=passed_on_an_ancestor(root, feature_sha, command)
        )
    lines = run.output.splitlines()
    interrupted = stopped_from_outside(run.exit_code) or CANCELLED_MARKER.search(run.output)
    if (
        interrupted
        and result.block is PublicationBlock.GATE_FAILED
        and not may_show_a_failure(report)
    ):
        runs = previous.inconclusive_runs if previous is not None else 0
        result = replace(result, inconclusive_runs=runs + 1)
    if result.inconclusive:
        return _record_inconclusive_run(root, result, previous)
    if not result.passed and not invocation_error:
        result = _with_the_time_facts(result, lines, ended_early=bool(interrupted))
    failures = 0 if result.passed else (previous.consecutive_failures if previous else 0) + 1
    result = replace(
        result,
        consecutive_failures=failures,
        route_backs=0 if result.passed else _route_backs_of(previous),
        invocation_error=invocation_error,
        skill_update_unchecked=not result.passed
        and still_contains_unchecked_skill_commit(root, feature_sha),
    )
    if not result.passed:
        warn_gate_failed(result)
    _save_record(root, result)
    if result.passed:
        take_back_gate_feedback(root)
    return result


def _with_the_time_facts(
    result: PublicationGateResult, lines: list[str], *, ended_early: bool
) -> PublicationGateResult:
    told = telling_lines(lines)
    missing = unreported_steps(result.pass_steps, reported_steps(told))
    checked, killed = without_killed_scenarios(lines)
    cut_off = failed_on_time_only(
        checked, stopped_by_limit=result.timed_out, command=result.command
    )
    too_slow = cut_off and (result.timed_out or not missing)
    passed, failed = steps_that_passed(told), steps_that_failed(told)
    output = "\n".join(lines)
    ended_early = ended_early or result.timed_out or TIME_BUDGET_MARKER.search(output) is not None
    only_passed_steps = bool(passed) and not failed
    seen = shows_correctness_failure(output) or any(
        step not in result.command.split()[-1:] for step in failed_steps(output)
    )
    unproven = cut_off or (not seen and (ended_early or only_passed_steps))
    limit = limit_that_ended(told, result.elapsed_seconds) if cut_off or result.timed_out else 0.0
    result = replace(result, reached_limit_seconds=limit)
    if not too_slow and not unproven:
        return result
    return replace(
        result,
        only_time_failed=too_slow,
        failure_excerpt="" if too_slow and failed else result.failure_excerpt,
        unproven=not too_slow,
        slowest_steps=", ".join(slowest_steps(told)),
        unreported_steps=missing,
        steps_passed=tuple(passed),
        steps_cut_off=tuple(failed) if cut_off else (),
        scenarios_ended_by_the_stop=killed if cut_off else 0,
    )


def _without_counts(result: PublicationGateResult) -> PublicationGateResult:
    return replace(
        result,
        consecutive_failures=0,
        route_backs=0,
        inconclusive_runs=0,
        pass_seconds=0.0,
        pass_steps=(),
    )


def _route_backs_of(previous: PublicationGateResult | None) -> int:
    return previous.route_backs if previous is not None else 0


def _pass_command_of(previous: PublicationGateResult | None, command: str) -> str:
    return command if previous is not None and previous.pass_command == command else ""


def _record_inconclusive_run(
    root: Path, result: PublicationGateResult, previous: PublicationGateResult | None
) -> PublicationGateResult:
    recorded = replace(
        result,
        consecutive_failures=previous.consecutive_failures if previous is not None else 0,
        route_backs=_route_backs_of(previous),
        told_development=(
            previous is not None and previous.awaits_repeat and previous.tree_sha == result.tree_sha
        ),
    )
    logger.warning(
        "Publication gate `{}` on tree {} was cancelled or stopped by a signal (exit {}), so "
        "it has no result; the commits have already landed, nothing is sent back to "
        "development yet, and the gate runs again after the next landing ({} of {} runs in a row "
        "without a result)",
        result.command,
        result.tree_sha,
        result.exit_code,
        result.inconclusive_runs,
        MAX_INCONCLUSIVE_GATE_RUNS,
    )
    _save_record(root, recorded)
    return recorded


def _record_misconfigured_gate(
    root: Path,
    declaration: GateDeclaration,
    tree_sha: str,
) -> PublicationGateResult:
    problem = (
        f"publication gate declared at {declaration.source} is misconfigured: {declaration.problem}"
    )
    logger.error(
        "project check did not run: {}; the commits landed unchecked, and so will later ones "
        "until that line declares a runnable command",
        problem,
    )
    result = PublicationGateResult(
        command=declaration.gate_key,
        tree_sha=tree_sha,
        exit_code=_INVOCATION_EXIT_CODE,
        timed_out=False,
        output_tail=problem,
        invocation_error=problem,
    )
    _save_record(root, result)
    return result


def last_publication_gate_result(root: Path) -> PublicationGateResult | None:
    return _load_record(root)


def red_publication_gate(
    root: Path, feature_sha: str = "HEAD", *, tree_of: TreeLookup | None = None
) -> PublicationGateResult | None:
    record = _red_record(root)
    if record is None:
        return None
    tree_sha = (tree_of or _tree_of)(root, feature_sha)
    return record if tree_sha and tree_sha == record.tree_sha else None


def _red_record(root: Path) -> PublicationGateResult | None:
    record = _load_record(root)
    if record is None or record.block is None or record.inconclusive:
        return None
    return record if declared_publication_gate(root) == record.command else None


def _record_with_earlier_failures(root: Path) -> PublicationGateResult | None:
    record = _load_record(root)
    if record is None or not record.never_passed or not record.earlier_failures:
        return None
    return record if declared_publication_gate(root) == record.command else None


def _gate_notice(root: Path, tree_of: TreeLookup | None) -> GateNotice | None:
    try:
        unrunnable = unrunnable_command_notice(root)
        if unrunnable is not None:
            return unrunnable
        result = _red_record(root) or _record_with_earlier_failures(root)
        if result is not None and result.has_rounds_left:
            result = red_publication_gate(root, tree_of=tree_of)
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("The publication gate record could not be checked for planning: {}", exc)
        return None
    return result.planning_notice() if result is not None else None


def red_gate_planning_notice(root: Path, *, tree_of: TreeLookup | None = None) -> str:
    notice = _gate_notice(root, tree_of)
    remember_planner_notice(root, notice)
    return notice.for_planner if notice is not None else ""


def commit_tree(root: Path, commit: str) -> str:
    return _tree_of(root, commit)


def checkout_holds_tree(root: Path, tree_sha: str) -> bool:
    try:
        return (
            bool(tree_sha)
            and _tree_of(root, "HEAD") == tree_sha
            and not has_uncommitted_changes(root)
        )
    except GIT_FAILURES as exc:
        logger.warning("Cannot tell whether {} holds exactly tree {}: {}", root, tree_sha, exc)
        return False


def publication_gate_feedback(
    root: Path, policy: PipelinePolicy, commit_phase: str
) -> PublicationGateFailed | None:
    loop_phase = publication_gate_loop_phase(policy, commit_phase)
    if loop_phase is None:
        leave_publication_gate_feedback(root, policy)
        return None
    result = _load_record(root)
    if result is None or not result.routes_back_to_development:
        return None
    _save_record(root, result.sent_back())
    write_loop_feedback(root, policy, loop_phase, result.feedback())
    return PublicationGateFailed(
        phase=commit_phase, detail=result.feedback(), ending=ending_of(result)
    )


def renew_publication_gate_feedback(root: Path) -> None:
    result = red_publication_gate(root)
    if result is None or result.told_development or result.invocation_error:
        return
    same_round = replace(result, route_backs=max(0, result.route_backs - 1))
    if replace_gate_feedback(root, same_round.feedback()):
        _save_record(root, replace(result, told_development=True))


def leave_publication_gate_feedback(root: Path, policy: PipelinePolicy) -> bool:
    result = _load_record(root)
    if result is None or not result.routes_back_to_development:
        return False
    loop_phase = next(
        (
            loop
            for name, definition in policy.phases.items()
            if definition.role == "commit"
            and (loop := publication_gate_loop_phase(policy, name)) is not None
        ),
        None,
    )
    if loop_phase is None or not write_loop_feedback(root, policy, loop_phase, result.feedback()):
        return False
    _save_record(root, result.sent_back())
    logger.warning(
        "Publication gate `{}` is red on tree {}, whose commits have already landed; its failure "
        "is left for the next development pass",
        result.command,
        result.tree_sha,
    )
    return True


__all__ = [
    "MAX_INCONCLUSIVE_GATE_RUNS",
    "MAX_PUBLICATION_GATE_FAILURES",
    "MIN_PUBLICATION_GATE_TIMEOUT_SECONDS",
    "PASS_TIME_TIMEOUT_MULTIPLIER",
    "PUBLICATION_GATE_TIMEOUT_SECONDS",
    "GateDeclaration",
    "GateRunner",
    "PublicationBlock",
    "PublicationGateFailed",
    "PublicationGateResult",
    "PublicationGateRun",
    "TreeCheck",
    "TreeLookup",
    "check_publication_gate",
    "checkout_holds_tree",
    "commit_tree",
    "declared_publication_gate",
    "gate_timeout_seconds",
    "last_publication_gate_result",
    "leave_publication_gate_feedback",
    "publication_gate_feedback",
    "publication_gate_loop_phase",
    "publication_gate_record_path",
    "red_publication_gate",
    "renew_publication_gate_feedback",
    "resolve_publication_gate",
]
