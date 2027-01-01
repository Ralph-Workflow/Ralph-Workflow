from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ralph.pipeline.gate_passed_since import gate_passed_since_notice
from ralph.project_policy.capture_failure_record import capture_block_notice
from ralph.prompts import template_engine
from ralph.prompts.developer.developer_prompt_inputs import DeveloperPromptInputs
from ralph.prompts.payload_refs import build_prompt_payload_variables, write_payload_to_directory

__all__ = [
    "DeveloperPromptInputs",
    "PlanningPromptInputs",
    "prompt_developer_iteration_xml_with_context",
    "prompt_planning_xml_with_context",
]
from ralph.prompts.template_engine import render_template
from ralph.prompts.template_rendering_error import TemplateRenderingError
from ralph.prompts.template_variables import timebox_template_variables
from ralph.prompts.types import SessionCapabilities, capability_template_variables
from ralph.skills.resolver import skill_template_variables

DEFAULT_DOCS_MCP_PORT = "localhost:6280"

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ralph.prompts.template_context import TemplateContext
    from ralph.workspace.protocol import Workspace


@dataclass(frozen=True)
class PlanningPromptInputs:
    prompt_content: str | None
    plan_content: str | None = None
    analysis_feedback_content: str | None = None
    plan_path: str = ""
    analysis_feedback_path: str = ""
    analysis_feedback_status: str = ""
    product_criteria_path: str = ""
    payload_root: str = ""
    last_retry_error: str = ""
    skills_inline_content: str = ""
    has_docs_mcp: bool = False
    development_budget_minutes: str = "unknown"
    development_max_parallel_workers: str = "unknown"
    installed_skills: tuple[str, ...] = ()
    skill_variables: Mapping[str, str] | None = None


def prompt_developer_iteration_xml_with_context(
    context: TemplateContext,
    inputs: DeveloperPromptInputs,
    workspace: Workspace,
    session_caps: SessionCapabilities,
    *,
    template_name: str = "developer_iteration.jinja",
) -> str:
    template_content = context.registry.get_template(template_name)
    product_criteria_path = inputs.product_criteria_path or workspace.absolute_path(
        ".agent/PRODUCT_CRITERIA.md"
    )
    payload_root = inputs.payload_root or workspace.absolute_path(".agent/tmp/prompt_payloads")
    is_continuation = inputs.is_continuation or (
        template_name == "developer_iteration_continuation.jinja"
    )

    skill_vars = dict(inputs.skill_variables or skill_template_variables(inputs.installed_skills))
    base_vars: dict[str, str] = {
        **skill_vars,
        "HIDE_ARTIFACT_SUBMISSION_GUIDANCE": "true",
        "LAST_RETRY_ERROR": inputs.last_retry_error,
        "GATE_PASSED_SINCE": gate_passed_since_notice(
            Path(workspace.absolute_path(".")), inputs.prompt_name_prefix
        ),
        "PRIOR_RESULT_STATUS": inputs.prior_result_status,
        "PRIOR_RESULT_MARKDOWN": inputs.prior_result_markdown,
        "PRIOR_SESSION_ID": inputs.prior_session_id,
        "PRIOR_RESULT_ORIGIN": inputs.prior_result_origin,
        "SKILLS_INLINE_CONTENT": inputs.skills_inline_content,
        "ANALYSIS_FEEDBACK_STATUS": inputs.analysis_feedback_status,
        "HAS_DOCS_MCP": "true" if inputs.has_docs_mcp else "",
        "VISUAL_CAPTURE_BLOCKED": capture_block_notice(workspace),
        "MEMORY_WATCH_COMMAND": inputs.memory_watch_command,
        "DOCS_MCP_PORT": DEFAULT_DOCS_MCP_PORT,
        "IS_CONTINUATION": "true" if is_continuation else "",
        "LAST_REVIEW_REJECTION_REASON": inputs.last_review_rejection_reason,
        "ROLLBACK_REF": inputs.rollback_ref or inputs.last_proposal_ref,
        "LAST_PROPOSAL_REF": inputs.rollback_ref or inputs.last_proposal_ref,
    }
    base_vars.update(
        timebox_template_variables(
            warn_epoch=inputs.dev_warn_epoch,
            deadline_epoch=inputs.dev_deadline_epoch,
        )
    )
    base_vars.update(
        _product_criteria_variables(
            inputs.prompt_content,
            product_criteria_path,
        )
    )
    payload_values = {
        "PLAN": inputs.plan_content or "(no plan available)",
        "ANALYSIS_FEEDBACK": inputs.analysis_feedback_content or "",
    }
    base_vars.update(
        _prompt_payload_variables(
            payload_values,
            workspace=workspace,
            payload_root=payload_root,
            prompt_name_prefix=inputs.prompt_name_prefix,
        )
    )
    if inputs.plan_path:
        base_vars.update({"PLAN": "", "PLAN_PATH": inputs.plan_path})
    if inputs.analysis_feedback_path:
        base_vars.update(
            {
                "ANALYSIS_FEEDBACK": "",
                "ANALYSIS_FEEDBACK_PATH": inputs.analysis_feedback_path,
            }
        )
    base_vars["ARTIFACT_HISTORY_PATH"] = inputs.artifact_history_path
    base_vars["ARTIFACT_HISTORY_DIR"] = inputs.artifact_history_dir

    capability_vars = capability_template_variables(
        session_caps.capabilities,
        session_caps.policy_flags,
        tool_name_prefix=session_caps.tool_name_prefix,
    )

    variables: Mapping[str, str] = {**base_vars, **capability_vars}

    try:
        return render_template(template_content, variables, context.partials)
    except TemplateRenderingError:
        return _render_static_fallback(
            context,
            "developer_iteration_fallback.jinja",
            variables,
        )


def prompt_planning_xml_with_context(
    context: TemplateContext,
    inputs: PlanningPromptInputs,
    workspace: Workspace,
    session_caps: SessionCapabilities,
    *,
    template_name: str = "planning.jinja",
) -> str:
    template_content = context.registry.get_template(template_name)
    product_criteria_path = inputs.product_criteria_path or workspace.absolute_path(
        ".agent/PRODUCT_CRITERIA.md"
    )
    payload_root = inputs.payload_root or workspace.absolute_path(".agent/tmp/prompt_payloads")

    skill_vars = dict(inputs.skill_variables or skill_template_variables(inputs.installed_skills))
    base_vars: dict[str, str] = {
        **skill_vars,
        "LAST_RETRY_ERROR": inputs.last_retry_error,
        "SKILLS_INLINE_CONTENT": inputs.skills_inline_content,
        "ANALYSIS_FEEDBACK_STATUS": inputs.analysis_feedback_status,
        "HAS_DOCS_MCP": "true" if inputs.has_docs_mcp else "",
        "DOCS_MCP_PORT": DEFAULT_DOCS_MCP_PORT,
        "DEVELOPMENT_BUDGET_MINUTES": inputs.development_budget_minutes,
        "DEVELOPMENT_MAX_PARALLEL_WORKERS": inputs.development_max_parallel_workers,
    }
    base_vars.update(
        _product_criteria_variables(
            inputs.prompt_content,
            product_criteria_path,
        )
    )
    if template_name == "planning_edit.jinja":
        base_vars.update(
            _prompt_payload_variables(
                {"ANALYSIS_FEEDBACK": inputs.analysis_feedback_content or ""},
                workspace=workspace,
                payload_root=payload_root,
                prompt_name_prefix="planning",
            )
        )
        if inputs.analysis_feedback_path:
            base_vars.update(
                {
                    "ANALYSIS_FEEDBACK": "",
                    "ANALYSIS_FEEDBACK_PATH": inputs.analysis_feedback_path,
                }
            )
    capability_vars = capability_template_variables(
        session_caps.capabilities,
        session_caps.policy_flags,
        tool_name_prefix=session_caps.tool_name_prefix,
    )

    variables: Mapping[str, str] = {**base_vars, **capability_vars}

    try:
        return render_template(template_content, variables, context.partials)
    except TemplateRenderingError:
        fallback_template = (
            "planning_edit_fallback.jinja"
            if template_name == "planning_edit.jinja"
            else "planning_fallback.jinja"
        )
        fallback_vars: dict[str, str] = {
            **skill_vars,
            **capability_vars,
            "PRODUCT_CRITERIA": inputs.prompt_content or "No requirements provided",
            "ANALYSIS_FEEDBACK": inputs.analysis_feedback_content or "",
            "ANALYSIS_FEEDBACK_STATUS": inputs.analysis_feedback_status,
            "LAST_RETRY_ERROR": inputs.last_retry_error,
            "SKILLS_INLINE_CONTENT": inputs.skills_inline_content,
            "PRODUCT_CRITERIA_PATH": product_criteria_path,
            "ANALYSIS_FEEDBACK_PATH": inputs.analysis_feedback_path
            or str(
                Path(workspace.absolute_path(".agent/tmp/prompt_payloads"))
                / "planning_analysis_feedback.txt"
            ),
            "HAS_DOCS_MCP": "true" if inputs.has_docs_mcp else "",
            "DOCS_MCP_PORT": DEFAULT_DOCS_MCP_PORT,
            "DEVELOPMENT_BUDGET_MINUTES": inputs.development_budget_minutes,
            "DEVELOPMENT_MAX_PARALLEL_WORKERS": inputs.development_max_parallel_workers,
        }
        return _render_static_fallback(
            context,
            fallback_template,
            fallback_vars,
        )


def _render_static_fallback(
    context: TemplateContext,
    template_name: str,
    variables: Mapping[str, str],
) -> str:
    template = context.registry.get_template(template_name)
    return template_engine.render_template(template, variables, context.partials)


def _prompt_payload_variables(
    values: Mapping[str, str],
    *,
    workspace: Workspace,
    payload_root: str,
    prompt_name_prefix: str,
) -> dict[str, str]:
    del workspace
    output_dir = Path(payload_root)
    return build_prompt_payload_variables(
        values,
        prompt_name_prefix=prompt_name_prefix,
        write_payload=lambda relative_path, content: write_payload_to_directory(
            output_dir,
            relative_path,
            content,
        ),
    )


def _product_criteria_variables(
    prompt_content: str | None, product_criteria_path: str
) -> dict[str, str]:
    del prompt_content
    return {"PRODUCT_CRITERIA": "", "PRODUCT_CRITERIA_PATH": product_criteria_path}
