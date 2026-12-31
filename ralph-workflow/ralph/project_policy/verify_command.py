from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.checked_accessors import as_str
from ralph.executor.process import ProcessExecutionError, ProcessRunOptions, run_process
from ralph.pipeline.gate_declaration import GateDeclaration
from ralph.project_policy import markers
from ralph.project_policy.models import PolicyFinding, ReadinessResult, ReadinessStatus

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ralph.pipeline.state import PipelineState
    from ralph.workspace.protocol import Workspace

VERIFY_COMMAND_FACT: Final[str] = "authoritative_verify_command"
VERIFICATION_POLICY_FILE: Final[str] = "verification-policy.md"
VERIFICATION_POLICY_RELPATH: Final[str] = f"{markers.CANONICAL_DIR}{VERIFICATION_POLICY_FILE}"
UNRUNNABLE_VERIFY_COMMAND_ID: Final[str] = (
    f"{markers.ID_CMD_UNUSABLE}:{VERIFICATION_POLICY_FILE}:fact-{VERIFY_COMMAND_FACT}"
)
_SYNTAX_CHECK_TIMEOUT_SECONDS: Final[float] = 10.0
_BACKTICK_COMMAND = re.compile(r"`([^`]+)`")
_NO_COMMAND = re.compile(r"PROJECT-FACT-UNRESOLVED|RALPH-PENDING\b|none(?=$|[\s.,;:\u2014-])")
_PARSEABLE_COMMANDS: deque[str] = deque(maxlen=64)
_UNPARSEABLE_COMMANDS: deque[str] = deque(maxlen=64)
_WARNED_PROSE: deque[tuple[str, str]] = deque(maxlen=64)


def _parses_as_shell(command: str) -> bool:
    if command in _PARSEABLE_COMMANDS:
        return True
    if command in _UNPARSEABLE_COMMANDS:
        return False
    try:
        verdict = (
            run_process(
                "sh",
                ("-n", "-c", command),
                options=ProcessRunOptions(
                    timeout=_SYNTAX_CHECK_TIMEOUT_SECONDS, label="publication-gate-syntax"
                ),
            ).returncode
            == 0
        )
    except ProcessExecutionError as exc:
        logger.debug("the shell syntax of the verify command could not be checked: {}", exc)
        return True
    (_PARSEABLE_COMMANDS if verdict else _UNPARSEABLE_COMMANDS).append(command)
    return verdict


def _warn_dropped_prose(source: str, command: str, prose: str) -> None:
    if (source, prose) in _WARNED_PROSE:
        return
    _WARNED_PROSE.append((source, prose))
    logger.warning(
        "Publication gate declared at {} mixes a command with prose; running `{}` and dropped {!r}",
        source,
        command,
        prose,
    )


def _resolve_declared_command(value: str, source: str) -> GateDeclaration:
    quoted = _BACKTICK_COMMAND.search(value)
    if quoted:
        return GateDeclaration(value, source, as_str(quoted.group(1), field="gate command").strip())
    if _parses_as_shell(value):
        return GateDeclaration(value, source, value)
    head = value.split(";", 1)[0].strip()
    if head and head != value and _parses_as_shell(head):
        _warn_dropped_prose(source, head, value[len(head) :].lstrip("; "))
        return GateDeclaration(value, source, head)
    return GateDeclaration(
        value, source, None, f"`{value}` is not a shell command the gate can run"
    )


def verify_command_in(content: str, path: str) -> GateDeclaration | None:
    prefix = f"{markers.FACT_MARKER} {VERIFY_COMMAND_FACT}:"
    for number, line in enumerate(content.splitlines(), start=1):
        if not line.startswith(prefix):
            continue
        value = line[len(prefix) :].strip()
        if not value or _NO_COMMAND.match(value):
            return None
        return _resolve_declared_command(value, f"{path}:{number}")
    return None


def declared_verify_command(root: Path) -> GateDeclaration | None:
    policy = root / VERIFICATION_POLICY_RELPATH
    try:
        content = policy.read_text(encoding="utf-8")
    except OSError:
        return None
    return verify_command_in(content, str(policy))


def unrunnable_verify_command(root: Path) -> GateDeclaration | None:
    try:
        content = (root / VERIFICATION_POLICY_RELPATH).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    declaration = verify_command_in(content, VERIFICATION_POLICY_RELPATH)
    return declaration if declaration is not None and declaration.command is None else None


def project_check_note(root: Path) -> str | None:
    declaration = unrunnable_verify_command(root)
    if declaration is None:
        return None
    return (
        f"project check did not run: {declaration.source} declares no runnable "
        f"{VERIFY_COMMAND_FACT}"
    )


def emit_missing_project_check(workspace: Workspace, emit: Callable[[str], None]) -> None:
    if workspace.exists(VERIFICATION_POLICY_RELPATH):
        content = workspace.read(VERIFICATION_POLICY_RELPATH)
        if verify_command_in(content, VERIFICATION_POLICY_RELPATH) is not None:
            return
    emit(
        f"no project check: {VERIFICATION_POLICY_RELPATH} declares no {VERIFY_COMMAND_FACT}, "
        "so this run's landed commits are not checked"
    )


def defer_verify_command_repair(
    result: ReadinessResult, state: PipelineState | None, emit: Callable[[str], None]
) -> ReadinessResult:
    if state is None or state.phase == state.policy_entry_phase:
        return result
    blocking = [finding for finding in result.findings if finding.blocking]
    if not blocking or any(
        finding.requirement_id != UNRUNNABLE_VERIFY_COMMAND_ID for finding in blocking
    ):
        return result
    emit(
        f"project check did not run: {blocking[0].missing_evidence}. The run resumes in "
        f"{state.phase}, so the repair waits for the next planning phase or fresh start."
    )
    return replace(
        result,
        status=ReadinessStatus.OPEN_POINTS if result.open_points else ReadinessStatus.READY,
    )


def readiness_line(result: ReadinessResult) -> str:
    unrepaired = any(
        finding.requirement_id == UNRUNNABLE_VERIFY_COMMAND_ID for finding in result.findings
    )
    state = "ready except for the verify command, which cannot run" if unrepaired else "ready"
    return f"project-policy-readiness: {state} ({len(result.changed_files)} files updated)"


def review_of_asked_work(uncovered: str) -> str:
    return (
        f"It asks for work in the plan: a plan in which {uncovered} is incomplete, so coverage is "
        "not met. A plan that does this work is not out of scope because of it."
    )


@dataclass(frozen=True)
class GateNotice:
    for_planner: str
    how_to_review: str

    @property
    def for_reviewer(self) -> str:
        return (
            f"{self.for_planner}\n\nRalph Workflow itself gave the planner the notice above. "
            f"{self.how_to_review}"
        )


def unrunnable_command_notice(root: Path) -> GateNotice | None:
    declaration = unrunnable_verify_command(root)
    if declaration is None:
        return None
    return GateNotice(
        for_planner=(
            "## THE PROJECT CHECK DID NOT RUN\n\n"
            f"{declaration.source}: {declaration.problem}, so landed commits are not checked. "
            "Nothing is blocked. Plan one small early unit that repairs only this line, unless "
            f"another unit already does: {_REPAIR}."
        ),
        how_to_review=(
            f"{review_of_asked_work('no unit repairs that line')} The fault is that the declared "
            "line is not a runnable command, not that the command it means fails: a passing run "
            "of that command does not refute the unit."
        ),
    )


_REPAIR: Final[str] = (
    f"write `{markers.FACT_MARKER} {VERIFY_COMMAND_FACT}:` followed by only the command, for "
    f"example `{markers.FACT_MARKER} {VERIFY_COMMAND_FACT}: make verify`, and move every "
    "explanation into the surrounding prose; text may stay on the line only when the command "
    "itself is in backticks"
)


def check_verify_command_fact(content: str, path: str, filename: str) -> list[PolicyFinding]:
    if filename != VERIFICATION_POLICY_FILE:
        return []
    declaration = verify_command_in(content, path)
    if declaration is None or declaration.command is not None:
        return []
    return [
        PolicyFinding(
            requirement_id=UNRUNNABLE_VERIFY_COMMAND_ID,
            path=path,
            missing_evidence=(
                f"{declaration.source}: {declaration.problem}, so the project check never runs"
            ),
            required_outcome=_REPAIR,
        )
    ]


def check_workspace_verify_command(workspace: Workspace) -> list[PolicyFinding]:
    if not workspace.exists(VERIFICATION_POLICY_RELPATH):
        return []
    return check_verify_command_fact(
        workspace.read(VERIFICATION_POLICY_RELPATH),
        VERIFICATION_POLICY_RELPATH,
        VERIFICATION_POLICY_FILE,
    )


__all__ = [
    "UNRUNNABLE_VERIFY_COMMAND_ID",
    "VERIFICATION_POLICY_RELPATH",
    "GateNotice",
    "check_verify_command_fact",
    "check_workspace_verify_command",
    "declared_verify_command",
    "defer_verify_command_repair",
    "emit_missing_project_check",
    "project_check_note",
    "readiness_line",
    "review_of_asked_work",
    "unrunnable_command_notice",
    "unrunnable_verify_command",
    "verify_command_in",
]
