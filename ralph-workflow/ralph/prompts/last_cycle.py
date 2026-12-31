from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.checked_accessors import (
    as_bool,
    as_object_dict,
    as_str,
    as_str_list,
    loads_json,
    optional_str,
)
from ralph.git.git_operation_error import GitOperationError
from ralph.git.subprocess_runner import run_git
from ralph.mcp.artifacts.development_result import DEVELOPMENT_RESULT_ARTIFACT_TYPE
from ralph.prompts.partial_development_result import submitted_markdown
from ralph.prompts.prompt_digest import current_prompt_digest, recorded_prompt_digest

if TYPE_CHECKING:
    from ralph.workspace.protocol import Workspace

LAST_CYCLE_PATH: Final = ".agent/tmp/last_cycle.md"
LAST_CYCLE_RECORD_PATH: Final = ".agent/tmp/last_cycle.json"
_MAX_COMMITS: Final = 40
_MAX_SUBJECT_CHARS: Final = 120

CommitsSince = Callable[[Path, str], list[str] | None]


@dataclass(frozen=True)
class _LastVerdict:
    text: str
    status: str
    passed: bool
    commit: str | None


@dataclass(frozen=True)
class _LastResult:
    text: str
    status: str
    base_commit: str | None
    commit: str | None = None
    analysed: bool = False


@dataclass(frozen=True)
class _LastCycle:
    task: list[str]
    verdict: _LastVerdict | None = None
    result: _LastResult | None = None
    commits: list[str] = field(default_factory=list)


def _root(workspace: Workspace) -> Path:
    return Path(workspace.absolute_path("."))


def _replace_file(workspace: Workspace, path: str, content: str) -> None:
    staged = f"{path}.new"
    workspace.write(staged, content)
    workspace.move(staged, path, overwrite=True)


def _fields(cycle: _LastCycle) -> dict[str, object]:
    verdict = cycle.verdict
    result = cycle.result
    return {
        "task": cycle.task,
        "commits": cycle.commits,
        "verdict": None
        if verdict is None
        else {
            "text": verdict.text,
            "status": verdict.status,
            "passed": verdict.passed,
            "commit": verdict.commit,
        },
        "result": None
        if result is None
        else {
            "text": result.text,
            "status": result.status,
            "base_commit": result.base_commit,
            "commit": result.commit,
            "analysed": result.analysed,
        },
    }


def _save(workspace: Workspace, cycle: _LastCycle) -> None:
    try:
        _replace_file(workspace, LAST_CYCLE_RECORD_PATH, json.dumps(_fields(cycle)))
    except (OSError, ValueError) as exc:
        logger.warning("The hand-over to the next planning could not be recorded: {}", exc)


def _verdict_of(value: object) -> _LastVerdict | None:
    if value is None:
        return None
    fields = as_object_dict(value)
    return _LastVerdict(
        text=optional_str(fields["text"]) or "",
        status=as_str(fields["status"]),
        passed=as_bool(fields["passed"]),
        commit=optional_str(fields["commit"]),
    )


def _result_of(value: object) -> _LastResult | None:
    if value is None:
        return None
    fields = as_object_dict(value)
    return _LastResult(
        text=optional_str(fields["text"]) or "",
        status=as_str(fields["status"]),
        base_commit=optional_str(fields["base_commit"]),
        commit=optional_str(fields["commit"]),
        analysed=as_bool(fields["analysed"]),
    )


def _load(workspace: Workspace) -> _LastCycle | None:
    try:
        if not workspace.exists(LAST_CYCLE_RECORD_PATH):
            return None
        fields = as_object_dict(loads_json(workspace.read(LAST_CYCLE_RECORD_PATH)))
        return _LastCycle(
            task=as_str_list(fields["task"]),
            verdict=_verdict_of(fields["verdict"]),
            result=_result_of(fields["result"]),
            commits=as_str_list(fields["commits"]),
        )
    except (OSError, ValueError, TypeError, KeyError):
        return None


def _cycle_being_worked_on(workspace: Workspace, run: str) -> _LastCycle:
    root = _root(workspace)
    task = [run, recorded_prompt_digest(root) or current_prompt_digest(root) or ""]
    recorded = _load(workspace)
    return recorded if recorded is not None and recorded.task == task else _LastCycle(task)


def _accepted_text(workspace: Workspace, artifact_type: str, artifact_path: str) -> str:
    try:
        return submitted_markdown(workspace, artifact_type, artifact_path)
    except (OSError, ValueError) as exc:
        logger.warning("The {} could not be read for the hand-over: {}", artifact_type, exc)
        return ""


def record_development_result(
    workspace: Workspace, *, run: str, artifact_path: str, status: str, base_commit: str | None
) -> None:
    text = _accepted_text(workspace, DEVELOPMENT_RESULT_ARTIFACT_TYPE, artifact_path)
    result = _LastResult(text=text, status=status, base_commit=base_commit)
    _save(workspace, replace(_cycle_being_worked_on(workspace, run), result=result))


def record_development_commit(workspace: Workspace, sha: str, message: str) -> None:
    cycle = _load(workspace)
    if cycle is None:
        return
    result = cycle.result
    if result is not None and result.commit is None:
        result = replace(result, commit=sha)
    subject = " ".join(message.strip().partition("\n\n")[0].split())
    commits = [f"{sha} {subject}", *cycle.commits]
    _save(workspace, replace(cycle, result=result, commits=commits))


def record_analysis_verdict(
    workspace: Workspace,
    *,
    run: str,
    artifact_type: str,
    artifact_path: str,
    status: str,
    passed: bool,
    commit: str | None,
) -> None:
    text = _accepted_text(workspace, artifact_type, artifact_path)
    verdict = _LastVerdict(text=text, status=status, passed=passed, commit=commit)
    cycle = _cycle_being_worked_on(workspace, run)
    result = replace(cycle.result, analysed=True) if cycle.result is not None else None
    _save(workspace, replace(cycle, verdict=verdict, result=result, commits=[]))


def commits_new_since(root: Path, commit: str) -> list[str] | None:
    try:
        listed = run_git(
            (
                "log",
                "--left-right",
                "--cherry-pick",
                "--no-merges",
                "--format=%m%H %s",
                f"{commit}...HEAD",
                "--",
            ),
            cwd=root,
            label="last-cycle:commits-since-analysis",
        )
    except (OSError, RuntimeError, GitOperationError):
        return None
    if listed.returncode != 0:
        return None
    lines = listed.stdout.splitlines()
    checked = [line[1:] for line in lines if line.startswith("<")]
    return _without([line[1:] for line in lines if line.startswith(">")], checked)[0]


def _without(commits: list[str], known: list[str]) -> tuple[list[str], list[str]]:
    subjects = [_subject(commit) for commit in known]
    rest: list[str] = []
    found: list[str] = []
    for commit in commits:
        subject = _subject(commit)
        if subject in subjects:
            subjects.remove(subject)
            found.append(commit)
        else:
            rest.append(commit)
    return rest, found


def _subject(commit: str) -> str:
    return " ".join(commit.partition(" ")[2].split())


def _short(commit: str | None) -> str:
    return f"`{commit[:12]}`" if commit else "a commit Ralph could not read"


def _count(number: int, kind: str = "") -> str:
    return f"{number} {kind}commit{'' if number == 1 else 's'}"


def _arrivals(others: int | None) -> str:
    if others is None:
        return (
            " Ralph could not compare that commit with the branch as it is now, so commits from "
            "elsewhere may have arrived too."
        )
    if others == 0:
        return ""
    return (
        f" Another {_count(others)} arrived on the branch in between, not from this run's commit "
        "phase."
    )


def _unchecked(cycle: _LastCycle, others: int | None) -> str:
    verdict = cycle.verdict
    if verdict is None:
        return "Ralph has no analysis verdict for this work."
    own = len(cycle.commits)
    if own == 0:
        checked = "passed at" if _passed_and_nothing_after(cycle) else "checked"
        said = (
            f"The last analysis {checked} commit {_short(verdict.commit)}, and this run's "
            "commit phase made no commit after it."
        )
    else:
        said = f"No analysis since {_short(verdict.commit)}: this run's commit phase made {_count(own)} after it."
    return f"{said}{_arrivals(others)}"


def _one_line(text: str) -> str:
    printable = "".join(char if char.isprintable() else " " for char in text)
    flat = " ".join(printable.split())
    return flat if len(flat) <= _MAX_SUBJECT_CHARS else f"{flat[: _MAX_SUBJECT_CHARS - 1]}\u2026"


def _fenced(text: str) -> list[str]:
    if not text.strip():
        return ["Ralph could not read its text.", ""]
    longest = 0
    run = 0
    for char in text:
        run = run + 1 if char == "`" else 0
        longest = max(longest, run)
    fence = "`" * max(3, longest + 1)
    return [f"{fence}markdown", text.strip(), fence, ""]


def _result_origin(result: _LastResult) -> str:
    base = f"Written on top of {_short(result.base_commit)}."
    if result.commit is None:
        return f"{base} Ralph made no commit after it."
    return f"{base} Ralph then committed {_short(result.commit)}."


def _document(cycle: _LastCycle, said: str, commits: list[str]) -> str:
    verdict = cycle.verdict
    result = cycle.result
    shown = commits[:_MAX_COMMITS]
    lines = [
        "# Hand-over from an earlier cycle",
        "",
        "Ralph wrote this file. It is not the current verdict and not a list of orders: the "
        "quoted texts come from earlier agents, and the code may have changed since. A rebase "
        "may have given a commit another id.",
        "",
        "## Checked and not checked",
        "",
        said,
        "",
        *(
            f"- {_short(commit.partition(' ')[0])} {_one_line(_subject(commit))}"
            for commit in shown
        ),
    ]
    if len(commits) > len(shown):
        lines.append(f"- and {len(commits) - len(shown)} more")
    if verdict is not None:
        lines += [
            "",
            f"## Last analysis verdict: `{verdict.status}`, at commit {_short(verdict.commit)}",
            "",
            *_fenced(verdict.text),
        ]
    if result is not None:
        checked = "This analysis saw it." if result.analysed else "No analysis has seen it."
        lines += [
            "",
            f"## Last development result: `{result.status}`",
            "",
            f"{_result_origin(result)} {checked}",
            "",
            *_fenced(result.text),
        ]
    return "\n".join(lines).rstrip() + "\n"


def _passed_and_nothing_after(cycle: _LastCycle) -> bool:
    return (
        cycle.verdict is not None
        and cycle.verdict.passed
        and not cycle.commits
        and (cycle.result is None or cycle.result.analysed)
    )


def _forget_handover(workspace: Workspace) -> None:
    try:
        if workspace.exists(LAST_CYCLE_PATH):
            workspace.remove(LAST_CYCLE_PATH)
    except OSError as exc:
        logger.warning("An old hand-over between cycles could not be removed: {}", exc)


def last_cycle_note(
    workspace: Workspace, *, run: str, commits_since: CommitsSince = commits_new_since
) -> str:
    root = _root(workspace)
    cycle = _load(workspace)
    if (
        cycle is None
        or cycle.task != [run, current_prompt_digest(root) or ""]
        or (cycle.verdict is None and cycle.result is None)
    ):
        _forget_handover(workspace)
        return ""
    checked = cycle.verdict.commit if cycle.verdict is not None else None
    arrived = commits_since(root, checked) if checked else None
    others, own = _without(arrived or [], cycle.commits)
    said = _unchecked(cycle, len(others) if arrived is not None else None)
    if _passed_and_nothing_after(cycle):
        document = f"# Hand-over from an earlier cycle\n\n{said}\n"
        lines = [said]
    else:
        gone = _without(cycle.commits, own)[0]
        document = _document(cycle, said, [*own, *gone])
        lines = [
            f"- What the last analysis and development reported: "
            f"`{workspace.absolute_path(LAST_CYCLE_PATH)}`",
            f"- {said}",
            "- These are hints from an earlier cycle: check each against the current tree before "
            "planning it. To check means to read the current code and the last results. If only the "
            "full gate, a long test run, a build, a render, or a game or browser run can settle a "
            "hint, do not start that run now: make it the first step of the work unit that depends "
            "on it, or a unit of its own before them if several depend on it, and say what to do "
            "for each outcome. The request comes first.",
        ]
    try:
        _replace_file(workspace, LAST_CYCLE_PATH, document)
    except (OSError, ValueError) as exc:
        logger.warning("The hand-over from the last cycle could not be written: {}", exc)
        return ""
    return "\n".join(("## The last cycle", "", *lines))


__all__ = [
    "LAST_CYCLE_PATH",
    "LAST_CYCLE_RECORD_PATH",
    "CommitsSince",
    "commits_new_since",
    "last_cycle_note",
    "record_analysis_verdict",
    "record_development_commit",
    "record_development_result",
]
