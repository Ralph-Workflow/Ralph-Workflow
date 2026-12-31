from __future__ import annotations

import json
import os
import re
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Final

from git import GitError
from loguru import logger

from ralph.agents.invoke.agent_temp_dir import contained_run_env, private_agent_tmpdir
from ralph.checked_accessors import as_bool, as_int, as_mapping, as_str
from ralph.executor.process import ProcessExecutionError, ProcessRunOptions, run_process
from ralph.failure_digest import without_passing_reports
from ralph.git.git_command_queue import WorktreeLeaseHolder, end_agent_lease, try_acquire_lease
from ralph.git.subprocess_runner import GitRunOptions, run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import atomic_write_text_if_changed
from ralph.pipeline.cpu_pressure import CpuPressure, shown_cpu_pressure
from ralph.pipeline.events.publication_gate_failed_event import PublicationGateFailed
from ralph.pipeline.gate_declaration import GateDeclaration
from ralph.pipeline.gate_failure_lines import (
    CANCELLED_MARKER,
    TIME_BUDGET_MARKER,
    TIME_BUDGET_MARKERS,
    digest_of_failures,
    excerpt_of_failures,
    failed_steps,
    shows_correctness_failure,
)
from ralph.pipeline.gate_loop_phase import publication_gate_loop_phase
from ralph.pipeline.gate_output import keep_gate_output, readable_gate_output
from ralph.pipeline.gate_passes import note_gate_pass, passed_on_an_ancestor
from ralph.pipeline.gate_time_facts import hang_hint, points_to_a_hang, time_facts
from ralph.pipeline.gate_time_limit import (
    failed_on_time_only,
    limit_that_ended,
    reported_steps,
    slowest_steps,
)
from ralph.pipeline.gate_warnings import warn_gate_failed, warn_time_only
from ralph.pipeline.planner_gate_notice import remember_planner_notice
from ralph.pipeline.publication_block import PublicationBlock
from ralph.pipeline.publication_gate_run import PublicationGateRun
from ralph.pipeline.publication_gate_slots import publication_gate_slot
from ralph.process.session_orphan_reaper import reaped_process_scope
from ralph.project_policy.verify_command import (
    GateNotice,
    declared_verify_command,
    review_of_asked_work,
    unrunnable_command_notice,
)
from ralph.prompts.payload_refs import sanitize_surrogates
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
_TIMEOUT_EXIT_CODE: Final[int] = 124
_TREE_LOOKUP_TIMEOUT_SECONDS: Final[float] = 30.0
_SHELL_DIAGNOSTIC = re.compile(r"^(?:/bin/)?sh: .*(?:syntax error|not found|unexpected)", re.I)
_INVOCATION_EXIT_CODES: Final[frozenset[int]] = frozenset({2, 127})
_NO_SLOT_EXIT_CODE: Final[int] = -1
_INVOCATION_EXIT_CODE: Final[int] = 2
_NOTICE_LINES: Final[int] = 3
_MOST_STEPS_KEPT: Final[int] = 60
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
    earlier_failures: str = ""
    pass_steps: tuple[str, ...] = ()
    unreported_steps: tuple[str, ...] = ()
    reached_limit_seconds: float = 0.0

    @property
    def failure_evidence(self) -> str:
        return f"{self.failure_digest}\n{self.output_tail}"

    @property
    def passed(self) -> bool:
        return self.exit_code == 0 and not self.timed_out

    @property
    def _interrupted(self) -> bool:
        return self.exit_code < 0 or CANCELLED_MARKER.search(self.failure_evidence) is not None

    @property
    def time_only(self) -> bool:
        if (
            self.passed
            or self.timed_out
            or self.invocation_error
            or shows_correctness_failure(self.failure_evidence)
        ):
            return False
        return TIME_BUDGET_MARKER.search(self.failure_evidence) is not None or (
            self._interrupted and self.inconclusive_runs >= MAX_INCONCLUSIVE_GATE_RUNS
        )

    @property
    def inconclusive(self) -> bool:
        if self.passed or self.timed_out or self.time_only:
            return False
        if shows_correctness_failure(self.failure_evidence):
            return False
        return self._interrupted and self.inconclusive_runs < MAX_INCONCLUSIVE_GATE_RUNS

    @property
    def block(self) -> PublicationBlock | None:
        if self.passed or self.time_only:
            return None
        return PublicationBlock.GATE_TIMED_OUT if self.timed_out else PublicationBlock.GATE_FAILED

    @property
    def routes_back_to_development(self) -> bool:
        return (
            self.block is not None
            and not self.inconclusive
            and not self.invocation_error
            and self.route_backs < self.most_rounds
        )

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
        return replace(self, route_backs=self.route_backs + 1)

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
        if self.only_time_failed:
            summary = f"{self._round}{time_facts(self)}\n{summary}"
        elif self.timed_out:
            summary = f"{time_facts(self).lstrip()}\n{summary}".lstrip()
        steps = failed_steps(self.failure_evidence)
        named = f" Failed steps named in the output: {', '.join(steps)}." if steps else ""
        task = (
            "It fails on time only: Ralph found no other failure in its output. "
            "Find out why the gate did not finish in time and make the slow steps faster; do not "
            "raise a limit and do not drop a check."
            if self.only_time_failed
            else "Fix the failures below so the gate passes."
            if not self.timed_out or shows_correctness_failure(self.failure_evidence)
            else "Find out from the output why the gate did not finish in time, and fix that."
        )
        return (
            f"Publication gate `{self.command}` {self._verdict} on tree {self.tree_sha}; the "
            f"run's commits already landed. {task}{self._newer_than_a_pass}{named}"
            f"{self._hang_hint}\n"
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

    def planning_notice(self) -> GateNotice:
        return GateNotice(self._planner_text, self._how_to_review)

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
        return review_of_asked_work("no unit covers the repair")

    @property
    def _planner_text(self) -> str:
        why = self._failure_lines
        if self._only_informs:
            verdict = (
                f"ended without a result (exit {self.exit_code})"
                if self.inconclusive or self.time_only
                else self._verdict
            )
            return (
                "## THE VERIFY COMMAND HAS NOT PASSED HERE YET\n\n"
                f"`{self.command}` {verdict} {self._checked_tree}. {self._why_only_told} "
                "The commits already landed and "
                f"nothing is blocked. {_NO_MASS_CLEAN_UP}\n{why}{self._slow_steps}"
                f"{self._output_location}{self._failures_before}"
            )
        if self.only_time_failed:
            return (
                "## THE VERIFY COMMAND IS TOO SLOW\n\n"
                f"`{self.command}` {self._verdict} {self._checked_tree}, on time "
                "only: Ralph found no other failure in its output. The commits already landed and nothing is "
                "blocked. Plan making it faster as an early unit unless another unit already "
                f"covers it; do not raise a limit and do not drop a check.\n{why}"
                f"{self._slow_steps}{self._output_location}"
            )
        before = f"{self._failures_before}\n{_NO_MASS_CLEAN_UP}" if self._failures_before else ""
        return (
            "## THE VERIFY COMMAND IS RED\n\n"
            f"`{self.command}` {self._verdict} {self._checked_tree}. The commits "
            "already landed and nothing is blocked. Plan the repair as an early unit unless "
            f"another unit already covers it.\n{why}{self._output_location}"
            f"{before}"
        )

    @property
    def _why_only_told(self) -> str:
        if self.never_passed:
            return (
                "It has never passed in this checkout, so Ralph cannot tell new failures from old "
                "ones and sends none of them back to development, new ones included."
            )
        return (
            "It passed on an earlier commit in another worktree but never in this checkout. Its "
            "failure already went back to development once; until it passes here, none is sent "
            "back again, because this checkout itself may lack something."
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
            "moves on with the gate still too slow."
        )

    @property
    def _slow_steps(self) -> str:
        return f"\nSlowest steps: {self.slowest_steps}." if self.slowest_steps else ""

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


GateRunner = Callable[[str, Path, float], PublicationGateRun]
TreeLookup = Callable[[Path, str], str]


def publication_gate_record_path(root: Path) -> Path:
    return root / _RECORD_PATH


def resolve_publication_gate(root: Path) -> GateDeclaration | None:
    return declared_verify_command(root)


def declared_publication_gate(root: Path) -> str | None:
    declaration = resolve_publication_gate(root)
    return declaration.gate_key if declaration is not None else None


def _invocation_error(run: PublicationGateRun) -> str:
    if run.timed_out or run.exit_code not in _INVOCATION_EXIT_CODES:
        return ""
    lines = [line.strip() for line in run.output.splitlines() if line.strip()]
    if lines and all(_SHELL_DIAGNOSTIC.search(line) for line in lines):
        return f"the gate command never started (exit {run.exit_code}): {lines[-1]}"
    return ""


def _run_gate_command(command: str, cwd: Path, timeout_seconds: float) -> PublicationGateRun:
    started, pressure = time.monotonic(), CpuPressure()
    run = _run_gate_process(command, cwd, timeout_seconds)
    elapsed = time.monotonic() - started
    return replace(run, elapsed_seconds=elapsed, cpu_pressure_percent=pressure.percent())


def _run_gate_process(command: str, cwd: Path, timeout_seconds: float) -> PublicationGateRun:
    with (
        private_agent_tmpdir() as tmpdir,
        reaped_process_scope("gate", owner_pid=os.getpid()) as scope_env,
    ):
        env = {**scope_env, **contained_run_env(tmpdir)}
        try:
            result = run_process(
                "sh",
                ("-c", f"exec 2>&1\n{command}"),
                options=ProcessRunOptions(
                    cwd=cwd, env=env, timeout=timeout_seconds, label="publication-gate"
                ),
            )
        except ProcessExecutionError as exc:
            return PublicationGateRun(
                exit_code=_TIMEOUT_EXIT_CODE,
                output=f"{exc.stdout}{exc.stderr}\n{exc}".lstrip("\n"),
                timed_out=True,
            )
    return PublicationGateRun(
        exit_code=result.returncode,
        output=f"{result.stdout}{result.stderr}",
        timed_out=result.returncode == _TIMEOUT_EXIT_CODE,
    )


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
            limit_seconds=_as_seconds(fields.get("limit_seconds", 0.0)),
            only_time_failed=as_bool(
                fields.get("only_time_failed", False), field="only_time_failed"
            ),
            slowest_steps=slowest,
            cpu_pressure_percent=None if pressure is None else _as_seconds(pressure),
            earlier_failures=str(fields.get("earlier_failures", "")),
            pass_steps=_as_names(fields.get("pass_steps")),
            unreported_steps=_as_names(fields.get("unreported_steps")),
            reached_limit_seconds=_as_seconds(fields.get("reached_limit_seconds", 0.0)),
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
        "time_only": result.time_only,
        "pass_seconds": result.pass_seconds,
        "pass_command": result.pass_command,
        "passed_on_ancestor": result.passed_on_ancestor,
        "elapsed_seconds": result.elapsed_seconds,
        "limit_seconds": result.limit_seconds,
        "only_time_failed": result.only_time_failed,
        "slowest_steps": result.slowest_steps,
        "cpu_pressure_percent": result.cpu_pressure_percent,
        "earlier_failures": result.earlier_failures,
        "pass_steps": list(result.pass_steps),
        "unreported_steps": list(result.unreported_steps),
        "reached_limit_seconds": result.reached_limit_seconds,
    }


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


_LEASE_RETRY_ATTEMPTS: Final[int] = 30
_LEASE_RETRY_SECONDS: Final[float] = 1.0


@contextmanager
def _checkout_lease(root: Path) -> Iterator[None]:
    lease = None
    for attempt in range(_LEASE_RETRY_ATTEMPTS):
        try:
            lease = try_acquire_lease(root, holder=WorktreeLeaseHolder(name="publication-gate"))
        except (GitError, OSError, RuntimeError, ValueError, KeyError):
            break
        if lease is not None:
            break
        if attempt + 1 < _LEASE_RETRY_ATTEMPTS:
            threading.Event().wait(_LEASE_RETRY_SECONDS)
    else:
        logger.info(
            "Publication gate runs without the checkout lease: another mutation of {} held it",
            root,
        )
    try:
        yield
    finally:
        if lease is not None:
            with suppress(OSError, RuntimeError, ValueError, KeyError):
                end_agent_lease(lease)


def _run_declared_gate(
    command: str, root: Path, timeout_seconds: float, runner: GateRunner | None
) -> PublicationGateRun | None:
    if runner is not None:
        return runner(command, root, timeout_seconds)
    with publication_gate_slot() as acquired:
        if not acquired:
            return None
        return _run_gate_command(command, root, timeout_seconds)


def check_publication_gate(
    root: Path,
    feature_sha: str,
    *,
    timeout_seconds: float | None = None,
    runner: GateRunner | None = None,
    tree_of: TreeLookup | None = None,
    load_share: float | None = None,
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
    with _checkout_lease(root):
        run = _run_declared_gate(command, root, timeout_seconds, runner)
    if run is None:
        return replace(
            PublicationGateResult(
                command=command,
                tree_sha=tree_sha,
                exit_code=_NO_SLOT_EXIT_CODE,
                timed_out=False,
                output_tail="no host-wide publication gate slot became free in time",
            ),
            route_backs=_route_backs_of(previous),
            pass_command=_pass_command_of(previous, command),
        )
    run = replace(run, output=readable_gate_output(run.output))
    invocation_error = _invocation_error(run)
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
        failure_digest=digest_of_failures(report),
        failure_excerpt=excerpt_of_failures(report) if run.exit_code != 0 else "",
        output_file=keep_gate_output(
            root,
            f"Publication gate `{command}` on tree {tree_sha}, exit {run.exit_code}",
            run.output,
        ),
        elapsed_seconds=run.elapsed_seconds,
        limit_seconds=timeout_seconds,
        cpu_pressure_percent=run.cpu_pressure_percent,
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
            _comparable_steps(run.output.splitlines())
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
    if result.inconclusive:
        return _record_inconclusive_run(root, result, previous)
    cleared = result.passed or result.time_only
    on_time = (
        not cleared
        and not invocation_error
        and failed_on_time_only(run.output.splitlines(), stopped_by_limit=result.timed_out)
    )
    lines = run.output.splitlines()
    if on_time or result.timed_out:
        result = replace(result, reached_limit_seconds=limit_that_ended(lines, run.elapsed_seconds))
    if on_time:
        result = replace(
            result,
            only_time_failed=True,
            slowest_steps=", ".join(slowest_steps(lines)),
            unreported_steps=_unreported(result.pass_steps, reported_steps(lines)),
        )
    failures = 0 if cleared else (previous.consecutive_failures if previous else 0) + 1
    result = replace(
        result,
        consecutive_failures=failures,
        route_backs=0 if result.passed else _route_backs_of(previous),
        invocation_error=invocation_error,
    )
    if result.time_only:
        warn_time_only(result)
    elif not result.passed:
        warn_gate_failed(result)
    _save_record(root, result)
    return result


def _comparable_steps(lines: list[str]) -> tuple[str, ...]:
    steps = reported_steps(lines)
    return steps if len(steps) <= _MOST_STEPS_KEPT else ()


def _unreported(expected: tuple[str, ...], reported: tuple[str, ...]) -> tuple[str, ...]:
    if not set(reported) <= set(expected):
        return ()
    return tuple(step for step in expected if step not in reported)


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
    same_tree = previous is not None and previous.tree_sha == result.tree_sha
    runs = (previous.inconclusive_runs if same_tree and previous is not None else 0) + 1
    recorded = replace(
        result,
        consecutive_failures=previous.consecutive_failures if previous is not None else 0,
        route_backs=_route_backs_of(previous),
        inconclusive_runs=runs,
    )
    if recorded.time_only:
        warn_time_only(recorded)
    else:
        logger.warning(
            "Publication gate `{}` on tree {} was cancelled or stopped by a signal (exit {}), so "
            "it has no result; the commits have already landed, nothing is sent back to "
            "development, and the gate runs again after the next landing ({} of {} runs without "
            "a result on this tree)",
            result.command,
            result.tree_sha,
            result.exit_code,
            runs,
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
        if result is not None and result.routes_back_to_development:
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


def run_advisory_publication_gate(
    root: Path, feature_sha: str, *, published_tree: str = ""
) -> PublicationGateResult | None:
    try:
        if published_tree and _tree_of(root, feature_sha) == published_tree:
            logger.info(
                "Publication gate skipped: {} adds nothing to the tree its target already published",
                feature_sha,
            )
            return None
        return check_publication_gate(root, feature_sha)
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("Publication gate could not run on {}: {}", feature_sha, exc)
        return None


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
        phase=commit_phase, detail=result.feedback(), timed_out=result.timed_out
    )


def write_loop_feedback(root: Path, policy: PipelinePolicy, loop_phase: str, feedback: str) -> bool:
    loop_target = policy.phases[loop_phase].transitions.on_loopback
    if not loop_target:
        return False
    from ralph.phases.required_artifacts import retry_hint_path

    hint = root / retry_hint_path(loop_target, pipeline_policy=policy)
    hint.parent.mkdir(parents=True, exist_ok=True)
    return atomic_write_text_if_changed(
        DEFAULT_FILE_BACKEND, hint, sanitize_surrogates(feedback), tmp_path=hint.with_suffix(".tmp")
    )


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
    "TIME_BUDGET_MARKERS",
    "GateDeclaration",
    "GateRunner",
    "PublicationBlock",
    "PublicationGateFailed",
    "PublicationGateResult",
    "PublicationGateRun",
    "TreeLookup",
    "check_publication_gate",
    "commit_tree",
    "declared_publication_gate",
    "gate_timeout_seconds",
    "last_publication_gate_result",
    "leave_publication_gate_feedback",
    "publication_gate_feedback",
    "publication_gate_loop_phase",
    "publication_gate_record_path",
    "red_publication_gate",
    "resolve_publication_gate",
    "run_advisory_publication_gate",
    "write_loop_feedback",
]
