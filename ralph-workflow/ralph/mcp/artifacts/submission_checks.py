from __future__ import annotations

from typing import TYPE_CHECKING, cast

from ralph.checked_accessors import as_str_list
from ralph.mcp.artifacts._incomplete_capture_sets import incomplete_set_diagnostics
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND, FileBackend
from ralph.mcp.artifacts.markdown import Diagnostic, parse_and_validate, parse_markdown_document
from ralph.mcp.artifacts.markdown.registry import get_spec
from ralph.mcp.artifacts.markdown.specs._plan_steps import step_number_map
from ralph.mcp.artifacts.markdown.specs.design_verdict import active_run_diagnostics
from ralph.mcp.artifacts.mixed_capture_sets import mixed_set_diagnostics
from ralph.project_policy._judged_point import judged_points
from ralph.project_policy._point_kind import unreadable_kinds
from ralph.project_policy.guard_coverage import guards_without_verdict
from ralph.project_policy.open_points import scope_refusals
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from pathlib import Path


def check_submission(
    workspace_root: Path,
    artifact_type: str,
    content: str,
    *,
    artifact_dir: Path,
    backend: FileBackend = DEFAULT_FILE_BACKEND,
) -> tuple[dict[str, object], list[Diagnostic]]:
    parsed_content, diagnostics = parse_and_validate(content, get_spec(artifact_type))
    if artifact_type == "design_verdict":
        diagnostics.extend(active_run_diagnostics(content))
        diagnostics.extend(incomplete_set_diagnostics(workspace_root, parsed_content, content))
        diagnostics.extend(mixed_set_diagnostics(workspace_root, parsed_content, content))
    if artifact_type == "policy_remediation_analysis_decision":
        diagnostics.extend(_policy_approval_diagnostics(workspace_root, parsed_content))
    if artifact_type == "planning_analysis_decision":
        diagnostics.extend(
            _planning_finding_target_diagnostics(
                artifact_dir / "plan.md", parsed_content, content, backend
            )
        )
    return parsed_content, diagnostics


def _policy_approval_diagnostics(
    workspace_root: Path, content: dict[str, object]
) -> list[Diagnostic]:
    raw_verdicts = content.get("criterion_verdicts")
    if not isinstance(raw_verdicts, list):
        return []
    verdicts = [str(verdict) for verdict in cast("list[object]", raw_verdicts)]
    policy = FsWorkspace(workspace_root)
    judged = judged_points(content.get("earlier_points"))
    refused = scope_refusals(policy, str(content.get("status")), judged)
    reported = [
        *as_str_list(content.get("what_came_up_short", [])),
        *as_str_list(content.get("open_points", [])),
        *verdicts,
    ]
    unreadable = unreadable_kinds(reported)
    if refused or unreadable:
        return [
            *(Diagnostic(1, "Earlier Points", "ANALYSIS022", text) for text in refused),
            *(Diagnostic(1, "Criterion Verdicts", "ANALYSIS022", text) for text in unreadable),
        ]
    if content.get("status") != "completed":
        return []
    missing = guards_without_verdict(policy, verdicts)
    if not missing:
        return []
    commands = "\n".join(f"- `{command}`" for command in missing)
    return [
        Diagnostic(
            1,
            "Criterion Verdicts",
            "ANALYSIS021",
            "an approval needs a verdict for every guard rail the policy declares as "
            "'deterministic:'. Name each command below in the Criterion: of its verdict, spelled "
            "as here; guard rails proven by the same seed may share one verdict. Judge the full "
            f"gate and the whole suite by their wiring, without running them:\n{commands}",
        )
    ]


def _planning_finding_target_diagnostics(
    plan_path: Path, parsed_content: dict[str, object], content: str, backend: FileBackend
) -> list[Diagnostic]:
    decision, _ = parse_markdown_document(content)
    target_lines = {
        item.identifier: item.line
        for section_name in ("What Came Up Short", "Criterion Verdicts")
        for section in decision.sections_named(section_name)
        for item in section.items
    }
    raw_targets = parsed_content.get("finding_targets", {})
    if not isinstance(raw_targets, dict):
        return []
    targets = {
        finding_id: target
        for finding_id, target in raw_targets.items()
        if isinstance(finding_id, str) and isinstance(target, str)
    }
    try:
        plan_content = backend.read_text(plan_path, encoding="utf-8")
    except (KeyError, OSError, UnicodeDecodeError):
        return [
            Diagnostic(
                target_lines.get(str(finding_id), 1),
                "What Came Up Short",
                "ANALYSIS004",
                "planning finding target cannot be validated because no submitted plan is available",
            )
            for finding_id in targets
        ]
    plan, _ = parse_markdown_document(plan_content)
    step_ids = step_number_map(plan, [])
    return [
        Diagnostic(
            target_lines.get(str(finding_id), 1),
            "What Came Up Short",
            "ANALYSIS004",
            f"planning finding references unknown step {target!r}; use an existing submitted plan step or 'Plan-level:'",
        )
        for finding_id, target in targets.items()
        if target != "plan-level" and target not in step_ids
    ]


__all__ = ["check_submission"]
