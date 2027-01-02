from __future__ import annotations

import json
import shlex
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.checked_accessors import as_object_dict, as_object_list, as_str, loads_json
from ralph.git.subprocess_runner import run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import atomic_write_text_if_changed
from ralph.mcp.tools.names import RalphToolName
from ralph.pipeline.events import AnalysisDecisionEvent, PipelineEvent

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from ralph.policy.models import PhaseDefinition

__all__ = [
    "ANALYSIS_TEMPLATE",
    "RESTORED_WORK_PATH",
    "analysis_accepted_the_work",
    "analysis_judged_the_work",
    "forget_resolved_work",
    "name_kept_versions",
    "remember_open_work",
    "remember_resolved_work",
    "resolved_work_for_analysis",
    "resolved_work_for_development",
]

ANALYSIS_TEMPLATE: Final = "development_analysis.jinja"
RESTORED_WORK_PATH: Final = ".agent/restored_work.json"
_SHOWN_FILES: Final = 50
_WAITING: Final = "waits_for_development"
_KEPT: Final = "refs/worktree/ralph-restored-work/"
_VERDICTS: Final = (PipelineEvent.ANALYSIS_SUCCESS, PipelineEvent.ANALYSIS_LOOPBACK)
_ERRORS: Final = (OSError, RuntimeError, ValueError, TypeError, KeyError)


def _ref(root: Path, *args: str) -> None:
    result = run_git(("update-ref", *args), cwd=root, label="policy-round:keep-restored")
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip()[:200])


@dataclass(frozen=True)
class _Kept:
    paths: tuple[str, ...]
    waits_for_development: bool = False


def _kept(value: object) -> _Kept:
    waits = isinstance(value, dict)
    listed = as_object_dict(value)[_WAITING] if waits else value
    return _Kept(tuple(as_str(path) for path in as_object_list(listed)), waits)


def _load(root: Path) -> dict[str, _Kept]:
    try:
        text = (root / RESTORED_WORK_PATH).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    return {sha: _kept(value) for sha, value in as_object_dict(loads_json(text)).items()}


def _save(root: Path, works: Mapping[str, _Kept]) -> None:
    content = {
        sha: {_WAITING: kept.paths} if kept.waits_for_development else kept.paths
        for sha, kept in works.items()
    }
    path = root / RESTORED_WORK_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text_if_changed(
        DEFAULT_FILE_BACKEND,
        path,
        json.dumps(content),
        tmp_path=path.with_suffix(".tmp"),
        encoding="utf-8",
    )


def _known(root: Path) -> dict[str, _Kept]:
    try:
        return _load(root)
    except _ERRORS as exc:
        logger.warning("{} cannot be read: {}", RESTORED_WORK_PATH, exc)
        return {}


def _remember(root: Path, sha: str, kept: _Kept) -> None:
    _ref(root, f"{_KEPT}{sha}", sha)
    _save(root, {**_known(root), sha: kept})


def remember_resolved_work(root: Path, sha: str, paths: Sequence[str]) -> None:
    _remember(root, sha, _Kept(tuple(sorted(paths))))


def remember_open_work(root: Path, sha: str, paths: Sequence[str]) -> None:
    _remember(root, sha, _Kept(tuple(sorted(paths)), waits_for_development=True))


def _judges_the_work(phase: PhaseDefinition) -> bool:
    templates = (phase.prompt_template or "", phase.loopback_prompt_template or ANALYSIS_TEMPLATE)
    return all(name.endswith(ANALYSIS_TEMPLATE) for name in templates)


def analysis_judged_the_work(phase: PhaseDefinition | None, event: object) -> bool:
    return (
        phase is not None
        and _judges_the_work(phase)
        and (isinstance(event, AnalysisDecisionEvent) or event in _VERDICTS)
    )


def analysis_accepted_the_work(phase: PhaseDefinition | None, event: object) -> bool:
    if phase is None or not _judges_the_work(phase):
        return False
    if isinstance(event, AnalysisDecisionEvent):
        route = phase.decisions.get(event.decision)
        return route is not None and route.target == phase.transitions.on_success
    return event is PipelineEvent.ANALYSIS_SUCCESS


def forget_resolved_work(root: Path) -> None:
    works = _known(root)
    waiting = {sha: kept for sha, kept in works.items() if kept.waits_for_development}
    if len(waiting) == len(works):
        return
    try:
        for sha in works.keys() - waiting.keys():
            _ref(root, "-d", f"{_KEPT}{sha}")
        if waiting:
            _save(root, waiting)
        else:
            (root / RESTORED_WORK_PATH).unlink(missing_ok=True)
    except _ERRORS as exc:
        logger.warning("the note about restored development work stays: {}", exc)


def name_kept_versions(root: Path) -> None:
    where = shlex.join(("git", "-C", str(root)))
    try:
        listed = run_git(
            ("for-each-ref", "--format=%(objectname)", _KEPT), cwd=root, label="policy-round:kept"
        )
    except _ERRORS as exc:
        logger.debug("the kept versions could not be listed: {}", exc)
        return
    kept = listed.stdout.split() if listed.returncode == 0 else []
    if kept:
        logger.warning(
            "Ralph still keeps {} earlier version(s) of development work that no analysis has "
            "compared yet: {}. Look at one with `{} show <id>`; remove one you don't need with "
            "`{} update-ref -d {}<id>`",
            len(kept),
            ", ".join(kept),
            where,
            where,
            _KEPT,
        )


def _saved_names(
    root: Path, sha: str, paths: Sequence[str], *, without_answer: Sequence[str] = ()
) -> frozenset[str]:
    args = ("ls-tree", "-r", "-z", "--name-only", sha, "--", *paths)
    result = run_git(args, cwd=root, label="policy-round:kept-names")
    if result.returncode != 0:
        return frozenset(without_answer)
    return frozenset(result.stdout.split("\0"))


def _lines(root: Path, sha: str, paths: Sequence[str]) -> list[str]:
    tracked = _saved_names(root, sha, paths, without_answer=paths)
    others = [path for path in paths if path not in tracked]
    new = _saved_names(root, f"{sha}^3", others) if others else frozenset[str]()
    return [
        f"- `{path}`: `{sha}:{path}`"
        if path in tracked
        else f"- `{path}`: `{sha}^3:{path}`"
        if path in new
        else f"- `{path}`: this run deleted it"
        for path in paths
    ]


def _notice(root: Path, tool_name_prefix: str, request: str) -> str:
    works = _known(root)
    if not works:
        return ""
    show = RalphToolName.GIT_SHOW.prompt_reference(tool_name_prefix=tool_name_prefix)
    files = [line for sha, kept in works.items() for line in _lines(root, sha, kept.paths)]
    listed = files[-_SHOWN_FILES:]
    if len(files) > len(listed):
        listed.append(f"- and {len(files) - len(listed)} more, listed in `{RESTORED_WORK_PATH}`")
    return "\n".join(
        (
            "## UNCOMMITTED WORK OF THIS RUN THAT CONFLICTED",
            "",
            "Ralph Workflow set this run's uncommitted work aside while other commits landed. "
            "Putting it back did not work cleanly for the files below: an agent resolved the "
            "conflict, or the file holds only what landed. Anything missing from this run's own "
            "version is in no commit of this branch. That version is kept; read it by passing the "
            f"reference after the file as `ref` to {show}.",
            "",
            *listed,
            "",
            request,
        )
    )


def resolved_work_for_development(root: Path, tool_name_prefix: str) -> str:
    notice = _notice(
        root,
        tool_name_prefix,
        "Compare these files with that version before you go on. Bring back behaviour that the "
        "plan still needs, together with what landed, and make sure that files this run added "
        "still have their callers.",
    )
    works = _known(root)
    if any(kept.waits_for_development for kept in works.values()):
        _save(root, {sha: _Kept(kept.paths) for sha, kept in works.items()})
    return notice


def resolved_work_for_analysis(root: Path, tool_name_prefix: str) -> str:
    return _notice(
        root,
        tool_name_prefix,
        "Compare each of these files with that version and name the result for each one in your "
        "decision. If behaviour that the plan needs is missing, or a file this run added has "
        "lost its callers, the work is not complete.",
    )
