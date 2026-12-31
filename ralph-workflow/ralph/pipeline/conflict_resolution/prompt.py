from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from loguru import logger

from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed
from ralph.mcp.protocol.capability_mapping import SessionDrain
from ralph.mcp.tools.client_tool_names import TOOL_NAME_PREFIX_PLACEHOLDER
from ralph.phases.required_artifacts import read_validation_retry_hint
from ralph.pipeline.conflict_resolution.conflict_versions import (
    file_version_calls,
    mainline_commit_lines,
    work_is_being_put_back,
)
from ralph.pipeline.conflict_resolution.graph import PHASE_RESOLUTION
from ralph.prompts.debug_dump import prompt_dump_path
from ralph.prompts.payload_refs import sanitize_surrogates
from ralph.prompts.template_engine import render_template
from ralph.prompts.template_registry import (
    load_partial_templates,
    packaged_template_root,
)
from ralph.prompts.template_variables import (
    capability_template_variables,
    default_caps_and_flags_for_drain,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from ralph.mcp.artifacts.file_backend import FileBackend
    from ralph.pipeline.conflict_resolution.rebase_loop import RebaseStop
    from ralph.pipeline.conflict_resolution.session import ResolutionSession

PROMPT_TEMPLATE_NAME = "conflict_resolution.jinja"

_RESOLUTION_DRAIN = SessionDrain.DEVELOPMENT

_UNKNOWN_PATHS_BODY = (
    "The conflicted paths could not be listed. Search the repository\n"
    "for files containing `<<<<<<< ` conflict markers and resolve every\n"
    "one of them."
)

__all__ = [
    "PROMPT_TEMPLATE_NAME",
    "PromptMaterializer",
    "materialize_round_prompt",
    "render_conflict_prompt",
]


class PromptMaterializer(Protocol):
    def __call__(
        self,
        *,
        root: Path,
        target: str,
        conflicted_paths: Sequence[str],
        round_index: int,
        round_cap: int,
        session: ResolutionSession,
        stop: RebaseStop | None,
        strategy_history: tuple[str, ...],
    ) -> Path | None: ...


def materialize_round_prompt(
    *,
    root: Path,
    target: str,
    conflicted_paths: Sequence[str],
    round_index: int,
    round_cap: int,
    session: ResolutionSession,
    stop: RebaseStop | None,
    strategy_history: tuple[str, ...] = (),
) -> Path | None:
    from ralph.pipeline.conflict_resolution._driver_events import render_round_prompt

    return render_round_prompt(
        root, target, conflicted_paths, round_index, round_cap, session, stop, strategy_history
    )


def render_conflict_prompt(
    *,
    root: Path,
    target: str,
    conflicted_paths: Sequence[str],
    auto_merged_paths: Sequence[str] = (),
    round_index: int,
    round_cap: int,
    surviving_marker_paths: Sequence[str],
    replaying_commit_sha: str | None = None,
    replaying_commit_subject: str | None = None,
    stop_index: int | None = None,
    stop_cap: int | None = None,
    strategy_history: Sequence[str] = (),
    backend: FileBackend = DEFAULT_FILE_BACKEND,
) -> Path | None:
    listed = [path for path in conflicted_paths if path.strip()] if root.is_dir() else []
    versions = file_version_calls(
        root, listed, target=target, rebasing=replaying_commit_sha is not None
    )
    mainline = mainline_commit_lines(root, listed, target=target, replayed_sha=replaying_commit_sha)
    putting_back = replaying_commit_sha is None and work_is_being_put_back(root)
    variables = {
        "work_put_back": "true" if putting_back else "",
        "repo_root": str(root),
        "target": target,
        "conflicted_block": _conflicted_block(root, conflicted_paths, versions.by_path),
        "versions_unknown": "" if versions.complete else "true",
        "mainline_commits_block": "\n".join(f"- {line}" for line in mainline),
        "auto_merged_block": "\n".join(f"- `{path}`" for path in auto_merged_paths if path.strip()),
        "round_index": str(round_index),
        "round_cap": str(round_cap),
        "feedback_block": _feedback_block(surviving_marker_paths),
        "replaying_commit_sha": replaying_commit_sha or "",
        "replaying_commit_subject": replaying_commit_subject or "",
        "stop_index": str(stop_index) if stop_index is not None else "",
        "stop_cap": str(stop_cap) if stop_cap is not None else "",
        "strategy_history": "\n".join(strategy_history),
        "LAST_RETRY_ERROR": read_validation_retry_hint(root, PHASE_RESOLUTION),
        **_session_preamble_variables(),
    }
    template_root = packaged_template_root()
    try:
        template_text = (template_root / PROMPT_TEMPLATE_NAME).read_text(encoding="utf-8")
        partials = load_partial_templates((template_root,))
        rendered = render_template(template_text, variables, partials)
    except (OSError, RuntimeError, ValueError, KeyError) as render_exc:
        logger.warning(
            "conflict_resolution: failed to render the resolution prompt: {}",
            render_exc,
        )
        return None

    prompt_path = root / prompt_dump_path(PHASE_RESOLUTION)
    try:
        backend.mkdir(prompt_path.parent, parents=True, exist_ok=True)
        write_text_if_changed(backend, prompt_path, sanitize_surrogates(rendered), encoding="utf-8")
    except OSError as write_exc:
        logger.warning(
            "conflict_resolution: failed to write the resolution prompt: {}",
            write_exc,
        )
        return None
    return prompt_path


def _session_preamble_variables() -> dict[str, str]:
    capabilities, policy_flags = default_caps_and_flags_for_drain(_RESOLUTION_DRAIN)
    variables = capability_template_variables(
        capabilities, policy_flags, tool_name_prefix=TOOL_NAME_PREFIX_PLACEHOLDER
    )
    variables["HIDE_ARTIFACT_SUBMISSION_GUIDANCE"] = "true"
    variables["SKILLS_INLINE_CONTENT"] = ""
    return variables


def _agent_prompt_sights(kinds: Mapping[str, object]) -> dict[str, object]:
    from ralph.pipeline.conflict_resolution.sight import (
        AGENT_ELIGIBLE_SIGHTS,
        ConflictKind,
        sight_for_kind,
    )

    eligible: dict[str, object] = {}
    for path, kind in kinds.items():
        if not isinstance(kind, ConflictKind):
            continue
        sight = sight_for_kind(kind)
        if sight in AGENT_ELIGIBLE_SIGHTS:
            eligible[path] = sight
    return eligible


def _conflicted_block(
    root: Path, conflicted_paths: Sequence[str], versions: Mapping[str, Sequence[str]]
) -> str:
    from ralph.pipeline.conflict_resolution.sight import (
        ConflictKind,
        classify_conflict_kinds,
    )

    listed = [path for path in conflicted_paths if path.strip()]
    if not listed:
        return _UNKNOWN_PATHS_BODY
    try:
        kinds = classify_conflict_kinds(root, tuple(listed)) if root.is_dir() else {}
    except (OSError, RuntimeError, ValueError, KeyError):
        kinds = {}
    eligible = _agent_prompt_sights(kinds)
    return "\n".join(
        (
            f"- `{path}`: choose delete or keep the modified content; "
            "this path has no raw conflict markers"
            if kinds.get(path) is ConflictKind.DELETE_MODIFY
            else f"- `{path}`"
        )
        + "".join(f"\n  - {version}" for version in versions.get(path, ()))
        for path in listed
        if not kinds or path in eligible
    )


def _feedback_block(surviving_marker_paths: Sequence[str]) -> str:
    listed = [path for path in surviving_marker_paths if path.strip()]
    if not listed:
        return ""
    bullets = "\n".join(f"- `{path}`" for path in listed)
    return (
        "\n## Why this round exists\n\n"
        "After the previous round these files STILL contained conflict "
        "markers:\n\n"
        f"{bullets}\n\n"
        "Resolve them completely this time. Every `<<<<<<<`, `=======` and "
        "`>>>>>>>` line must be gone.\n"
    )
