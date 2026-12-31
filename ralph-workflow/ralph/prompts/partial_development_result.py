from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final

from ralph.checked_accessors import as_object_dict, as_str, loads_json, optional_str
from ralph.mcp.artifacts.development_result import DEVELOPMENT_RESULT_ARTIFACT_TYPE
from ralph.mcp.artifacts.handoffs import handoff_path_for_artifact
from ralph.mcp.artifacts.plan._section_registry import PLAN_ARTIFACT_PATH

if TYPE_CHECKING:
    from ralph.workspace.protocol import Workspace

PARTIAL_DEVELOPMENT_RESULT_PATH: Final = ".agent/tmp/partial_development_result.json"


@dataclass(frozen=True)
class PartialDevelopmentResult:
    markdown: str
    plan_digest: str
    base_commit: str | None = None
    commit: str | None = None

    def origin(self) -> str:
        base = (
            f"It was written on top of commit {self.base_commit[:12]}" if self.base_commit else ""
        )
        if self.commit is None:
            return f"{base}; Ralph has made no commit after it." if base else ""
        after = (
            f"The commit Ralph made after it is {self.commit[:12]}; a later rebase may have "
            "given that commit another id."
        )
        return f"{base}. {after}" if base else after


def submitted_markdown(workspace: Workspace, artifact_type: str, artifact_path: str) -> str:
    handoff = handoff_path_for_artifact(artifact_type)
    for path in (handoff, artifact_path):
        if path is not None and workspace.exists(path):
            text = workspace.read(path)
            if text:
                return text
    return ""


def _current_plan(workspace: Workspace) -> str:
    plan = submitted_markdown(workspace, "plan", PLAN_ARTIFACT_PATH).strip()
    return hashlib.sha256(plan.encode("utf-8", "surrogatepass")).hexdigest()


def _save(workspace: Workspace, result: PartialDevelopmentResult) -> None:
    fields: dict[str, object] = {
        "markdown": result.markdown,
        "plan_digest": result.plan_digest,
        "base_commit": result.base_commit,
        "commit": result.commit,
    }
    workspace.write(PARTIAL_DEVELOPMENT_RESULT_PATH, json.dumps(fields))


def discard_partial_development_result(workspace: Workspace) -> None:
    if workspace.exists(PARTIAL_DEVELOPMENT_RESULT_PATH):
        workspace.remove(PARTIAL_DEVELOPMENT_RESULT_PATH)


def _load(workspace: Workspace) -> PartialDevelopmentResult | None:
    if not workspace.exists(PARTIAL_DEVELOPMENT_RESULT_PATH):
        return None
    try:
        fields = as_object_dict(loads_json(workspace.read(PARTIAL_DEVELOPMENT_RESULT_PATH)))
        return PartialDevelopmentResult(
            markdown=as_str(fields["markdown"]),
            plan_digest=as_str(fields["plan_digest"]),
            base_commit=optional_str(fields["base_commit"]),
            commit=optional_str(fields["commit"]),
        )
    except (OSError, ValueError, TypeError, KeyError):
        return None


def remember_development_result(
    workspace: Workspace, *, artifact_path: str, partial: bool, base_commit: str | None
) -> None:
    markdown = submitted_markdown(workspace, DEVELOPMENT_RESULT_ARTIFACT_TYPE, artifact_path)
    if partial and markdown:
        plan = _current_plan(workspace)
        _save(workspace, PartialDevelopmentResult(markdown, plan, base_commit))
    else:
        discard_partial_development_result(workspace)


def development_result_of_the_current_plan(
    workspace: Workspace, *, artifact_path: str
) -> PartialDevelopmentResult | None:
    remembered = _load(workspace)
    submitted = submitted_markdown(workspace, DEVELOPMENT_RESULT_ARTIFACT_TYPE, artifact_path)
    plan = _current_plan(workspace)
    if submitted and (remembered is None or remembered.markdown != submitted):
        return PartialDevelopmentResult(submitted, plan)
    if remembered is not None and remembered.plan_digest == plan:
        return remembered
    if not submitted:
        discard_partial_development_result(workspace)
    return None


def record_partial_development_commit(workspace: Workspace, sha: str) -> None:
    result = _load(workspace)
    if result is not None and result.commit is None:
        _save(workspace, replace(result, commit=sha))


__all__ = [
    "PARTIAL_DEVELOPMENT_RESULT_PATH",
    "PartialDevelopmentResult",
    "development_result_of_the_current_plan",
    "discard_partial_development_result",
    "record_partial_development_commit",
    "remember_development_result",
    "submitted_markdown",
]
