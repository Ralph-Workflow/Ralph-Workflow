from __future__ import annotations

import itertools
import re
import sys
from collections import Counter
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from jinja2 import Environment, meta, nodes

from ralph.mcp.protocol.capability_mapping import SessionDrain
from ralph.prompts.template_context import TemplateContext
from ralph.prompts.template_engine import TemplateRenderer
from ralph.prompts.template_registry import packaged_template_root
from ralph.prompts.template_rendering_error import TemplateRenderingError
from ralph.prompts.template_variables import (
    capability_template_variables,
    default_caps_and_flags_for_drain,
)
from ralph.testing._audit_scan_scope import require_files

_MIN_DUPLICATE_PARAGRAPH_CHARS = 120

_MAX_CONSECUTIVE_BLANK_LINES = 2

_DUPLICATION_PREVIEW_CHARS = 60

_JINJA_MARKERS: tuple[str, ...] = ("{{", "{%", "{#")

_DEPRECATED_WORKER_ROLE_VARIABLE = "IS_" + "WORKER"

_FENCE_RE = re.compile(r"^\s*(?:```|~~~)")

_TEMPLATE_FILE_RE = re.compile(r"[\w./-]+\.(?:j2|jinja)\b")
_SECTION_POINTER_RE = re.compile(r'"([^"]+)"\s+section\b')


@runtime_checkable
class _NameNodeView(Protocol):
    name: str
    ctx: str


@runtime_checkable
class _IfNodeView(Protocol):
    test: nodes.Node
    body: list[nodes.Node]
    elif_: list[nodes.Node]
    else_: list[nodes.Node]


def _group_sort_key(group: frozenset[str]) -> tuple[int, tuple[str, ...]]:
    return len(group), tuple(sorted(group))


_HEADING_RE = re.compile(r"^#{1,6} \S")
_TEMPLATE_REFERENCE_RE = re.compile(
    r"{%\s*(?:include|from|import)\s+['\"](?P<name>[^'\"]+)['\"]",
    re.DOTALL,
)
_ASSIGNMENT_RE = re.compile(r"{%\s*set\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\b")
_JINJA_COMMENT_RE = re.compile(r"{#.*?#}", re.DOTALL)

_ENGINE_GLOBAL_NAMES: frozenset[str] = frozenset({"raise_error"})

_BRANCH_VALUES: dict[str, tuple[str, ...]] = {
    "ANALYSIS_FEEDBACK": ("Analysis feedback F-1 requires a focused repair.",),
    "ANALYSIS_FEEDBACK_PATH": (".agent/tmp/analysis_feedback.md",),
    "ANALYSIS_FEEDBACK_STATUS": ("failed", "request_changes"),
    "ARTIFACT_HISTORY_PATH": (".agent/artifacts/history/index.md",),
    "DEV_FORCE_CUT": ("true",),
    "DEV_MINUTES_LEFT_COMMAND": (
        'now=$(date +%s); echo "$(( (1767366240 - now) / 60 )) minutes left"',
    ),
    "DEV_REMAINING_MINUTES": ("30",),
    "DEV_WARN_REMAINING_MINUTES": ("45",),
    "DEV_WORKER_LIMIT_MS": ("1800000",),
    "DOCS_LOOKUP_ACTION": ("revising the plan",),
    "DOCS_LOOKUP_INTENT": ("When researching library APIs:",),
    "DOCS_LOOKUP_PHASE": ("development",),
    "DOCS_LOOKUP_VARIANT": ("", "long", "short", "short_block"),
    "DOCS_MCP_PORT": ("localhost:6280",),
    "GATE_PASSED_SINCE": (
        "The project check `make verify` that sent this phase back has passed since.",
    ),
    "HAS_DOCS_MCP": ("true",),
    "HIDE_ARTIFACT_SUBMISSION_GUIDANCE": ("true",),
    "ISSUES": ("Issue I-1 remains unresolved.",),
    "ISSUES_PATH": (".agent/tmp/issues.md",),
    "IS_CONTINUATION": ("true",),
    "LAST_PROPOSAL_REF": ("refs/ralph/proposals/run-42/7", "refs/ralph/proposals/run-01/2"),
    "LAST_REVIEW_REJECTION_REASON": (
        "Mass deletion: the proposal removes 120 tracked files.",
        "mass deletion exceeded threshold: 42 files deleted",
    ),
    "LAST_RETRY_ERROR": ("Previous submission failed validation.",),
    "MEMORY_WATCH_COMMAND": ("grep ^full /sys/fs/cgroup/run/memory.pressure",),
    "OPTIONAL_CONTEXT_PATHS": ("- `.agent/artifacts/development_result.md`",),
    "PRIOR_RESULT_ORIGIN": ("It was written on top of commit 0123456789ab.",),
    "PRIOR_RESULT_STATUS": ("partial",),
    "PRIOR_SESSION_ID": ("worker-session-7",),
    "PROPOSAL_REF": ("", "refs/ralph/proposals/run-42/7"),
    "ROLLBACK_REF": ("refs/ralph/proposals/run-42/7", "refs/ralph/proposals/run-01/2"),
    "SKILL_INSTALLED_ANTISLOP": ("true",),
    "SKILL_INSTALLED_SYSTEMATIC_DEBUGGING": ("true",),
    "SKILL_INSTALLED_TEST_DRIVEN_DEVELOPMENT": ("true",),
    "SKILL_INSTALLED_VERIFICATION_BEFORE_COMPLETION": ("true",),
    "planning_unit_split_allowed": ("true",),
    "full_gate_forbidden": ("true",),
    "SKILLS_INLINE_CONTENT": ("Use the audit-inline skill instructions.",),
    "PARTIAL_CHILD_EDITS": ("", "`ses_child_a`, `ses_child_b`"),
    "ROUND_WAS_CUT": ("", "true"),
    "SOFT_TRIPWIRES": (
        "- oversized binary: assets/hero.png (1.4 MB)",
        "- mass deletion: 42 tracked files deleted (count: 42)\n"
        "- protected path overwrite: src/secrets.env modified (path: src/secrets.env)",
    ),
    "analysis_feedback_block": ("Analysis feedback block F-1.",),
    "starter_requirements_block": (
        '- `verification-policy.md`, "Gate leaves nothing running": "no process survives"',
    ),
    "follow_up_review": ("true",),
    "review_may_send_back": ("true",),
    "points_unknown": ("true",),
    "open_points_block": ("- [OP-1] (sent back) Criterion: `make lint` rejects a bypass.",),
    "round_commits_block": ("- `0123456789abcdef`",),
    "round_uncommitted_block": ("- `tools/audit.sh`",),
    "landing_refusals_block": ("- tools/audit.sh: contains a value shaped like a token",),
    "auto_merged_block": ("- `crates/audio/src/lib.rs`",),
    "versions_unknown": ("true",),
    "work_put_back": ("true",),
    "deletions_file": (".agent/tmp/conflict_deletions.json",),
    "mainline_commits_block": ("- `0123abc` `fix(audio): keep the mix in range`",),
    "analysis_feedback_status": ("failed",),
    "replaying_commit_sha": ("0123456789abcdef",),
    "shipped_skills_mode": ("planning", "development"),
    "show_plan_edit_guidance": ("true",),
    "strategy_history": ("rebase_resolver: unresolved shared.txt",),
    "VISUAL_CAPTURE_BLOCKED": ("Visual capture is blocked: the capture command failed.",),
}

_MUTUALLY_EXCLUSIVE_BRANCH_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"ANALYSIS_FEEDBACK", "ANALYSIS_FEEDBACK_PATH"}),
    frozenset({"ISSUES", "ISSUES_PATH"}),
)

_TOP_LEVEL_DRAINS: dict[str, SessionDrain] = {
    "commit_review": SessionDrain.COMMIT,
    "commit_message": SessionDrain.COMMIT,
    "commit_simplified": SessionDrain.COMMIT,
    "conflict_resolution": SessionDrain.DEVELOPMENT,
    "developer_iteration": SessionDrain.DEVELOPMENT,
    "developer_iteration_continuation": SessionDrain.DEVELOPMENT,
    "developer_iteration_fallback": SessionDrain.DEVELOPMENT,
    "development_analysis": SessionDrain.DEVELOPMENT_ANALYSIS,
    "planning": SessionDrain.PLANNING,
    "planning_analysis": SessionDrain.ANALYSIS,
    "planning_edit": SessionDrain.PLANNING,
    "planning_edit_fallback": SessionDrain.PLANNING,
    "planning_fallback": SessionDrain.PLANNING,
    "policy_remediation": SessionDrain.DEVELOPMENT,
    "policy_remediation_analysis": SessionDrain.ANALYSIS,
}

_ARTIFACT_SUBMISSION_HARNESS = """\
{% from 'shared/_artifact_submission.j2' import render_artifact_submission %}
{% set audit_example -%}
---
type: skip
reason: Audit example.
---
{%- endset %}
{{ render_artifact_submission(
    'commit_message',
    SUBMIT_MD_ARTIFACT_TOOL_REFERENCE,
    audit_example,
    write_file_tool_reference=AUDIT_WRITE_FILE_TOOL_REFERENCE,
    verify_tool_reference=AUDIT_VERIFY_TOOL_REFERENCE
) }}
"""
_PAYLOAD_SECTION_HARNESS = """\
{% from 'shared/_payload_section.j2' import render_payload_section, render_payload_path %}
{{ render_payload_section('AUDIT PAYLOAD', AUDIT_PAYLOAD, AUDIT_PAYLOAD_PATH) }}
{{ render_payload_path('AUDIT REQUIRED PAYLOAD', AUDIT_REQUIRED_PAYLOAD_PATH) }}
"""
_OPTIONAL_SKILL_HARNESS = """\
{% from 'shared/_optional_artifact_skill_pointer.j2'
   import render_optional_artifact_skill_pointer %}
{{ render_optional_artifact_skill_pointer(
    'audit-skill',
    '.agent/artifact-formats/audit.md'
) }}
"""
_ANALYSIS_CONTEXT_HARNESS = """\
{% from 'shared/_payload_section.j2' import render_payload_section %}
{% include 'shared/_analysis_context.j2' %}
"""


@dataclass(frozen=True)
class _RenderTarget:
    name: str
    source: str
    drain: SessionDrain
    fixed_scenarios: tuple[tuple[str, dict[str, str]], ...] = ()


def _render_targets(context: TemplateContext) -> tuple[_RenderTarget, ...]:
    template_root = packaged_template_root()
    targets = [
        _RenderTarget(
            name=path.stem,
            source=context.registry.get_template(path.stem),
            drain=_TOP_LEVEL_DRAINS[path.stem],
        )
        for path in require_files(template_root, sorted(template_root.glob("*.jinja")))
    ]

    fixed_scenarios_by_name: dict[str, tuple[tuple[str, dict[str, str]], ...]] = {
        "shared/_artifact_submission": (
            (
                "baseline",
                {
                    "AUDIT_VERIFY_TOOL_REFERENCE": "",
                    "AUDIT_WRITE_FILE_TOOL_REFERENCE": "",
                },
            ),
            (
                "verify-tool=on",
                {
                    "AUDIT_VERIFY_TOOL_REFERENCE": "`ralph_verify_md_artifact`",
                    "AUDIT_WRITE_FILE_TOOL_REFERENCE": "",
                },
            ),
            (
                "write-fallback=on",
                {
                    "AUDIT_VERIFY_TOOL_REFERENCE": "",
                    "AUDIT_WRITE_FILE_TOOL_REFERENCE": "`write_file`",
                },
            ),
        ),
        "shared/_payload_section": (
            (
                "inline",
                {
                    "AUDIT_PAYLOAD": "Audit payload body.",
                    "AUDIT_PAYLOAD_PATH": "",
                    "AUDIT_REQUIRED_PAYLOAD_PATH": ".agent/tmp/required.md",
                },
            ),
            (
                "file-reference",
                {
                    "AUDIT_PAYLOAD": "",
                    "AUDIT_PAYLOAD_PATH": ".agent/tmp/audit-payload.md",
                    "AUDIT_REQUIRED_PAYLOAD_PATH": ".agent/tmp/required.md",
                },
            ),
        ),
    }
    harnesses = {
        "shared/_analysis_context": _ANALYSIS_CONTEXT_HARNESS,
        "shared/_artifact_submission": _ARTIFACT_SUBMISSION_HARNESS,
        "shared/_optional_artifact_skill_pointer": _OPTIONAL_SKILL_HARNESS,
        "shared/_payload_section": _PAYLOAD_SECTION_HARNESS,
    }
    for name in sorted(key for key in context.partials if key.startswith("shared/")):
        source = harnesses.get(name, f"{{% include '{name}.j2' %}}")
        targets.append(
            _RenderTarget(
                name=name,
                source=source,
                drain=(
                    SessionDrain.PLANNING
                    if name == "shared/_mcp_tools"
                    else SessionDrain.DEVELOPMENT
                ),
                fixed_scenarios=fixed_scenarios_by_name.get(name, ()),
            )
        )
    return tuple(targets)


def _referenced_variable_names(sources: dict[str, str]) -> set[str]:
    environment = Environment(autoescape=True)
    names: set[str] = set()
    for source in sources.values():
        names |= meta.find_undeclared_variables(environment.parse(source))
    return names - _ENGINE_GLOBAL_NAMES


def _base_variables(sources: dict[str, str]) -> dict[str, str]:
    return {name: f"[audit-value {name}]" for name in sorted(_referenced_variable_names(sources))}


def _loaded_names(node: nodes.Node) -> set[str]:
    names: set[str] = set()
    if isinstance(node, _NameNodeView) and node.ctx == "load":
        names.add(node.name)
    for child in node.iter_child_nodes():
        names.update(_loaded_names(child))
    return names


def _conditional_variable_groups(
    sources: dict[str, str],
) -> tuple[frozenset[str], ...]:
    environment = Environment(autoescape=True)
    groups: set[frozenset[str]] = set()
    for source in sources.values():
        parsed = environment.parse(source)
        undeclared = meta.find_undeclared_variables(parsed)

        def walk(
            node: nodes.Node,
            ancestors: frozenset[str],
            undeclared_names: set[str],
        ) -> None:
            if isinstance(node, _IfNodeView):
                condition_names = frozenset(_loaded_names(node.test) & undeclared_names)
                path_names = (ancestors | condition_names) - _ENGINE_GLOBAL_NAMES
                if path_names:
                    groups.add(path_names)
                for child in node.body:
                    walk(child, path_names, undeclared_names)
                for child in node.elif_:
                    walk(child, path_names, undeclared_names)
                for child in node.else_:
                    walk(child, path_names, undeclared_names)
                return
            for child in node.iter_child_nodes():
                walk(child, ancestors, undeclared_names)

        walk(parsed, frozenset(), undeclared)
    return tuple(sorted(groups, key=_group_sort_key))


def _conditional_variable_names(sources: dict[str, str]) -> set[str]:
    groups = _conditional_variable_groups(sources)
    return set().union(*groups) if groups else set()


def _normalized_partial_name(name: str) -> str:
    for suffix in (".jinja", ".j2", ".txt"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def _referenced_partial_names(source: str) -> set[str]:
    uncommented = _JINJA_COMMENT_RE.sub("", source)
    return {
        _normalized_partial_name(match.group("name"))
        for match in _TEMPLATE_REFERENCE_RE.finditer(uncommented)
    }


def _template_source_closure(source: str, partials: dict[str, str]) -> dict[str, str]:
    closure = {"__main__": source}
    pending = [source]
    while pending:
        current = pending.pop()
        for name in _referenced_partial_names(current):
            if name in closure:
                continue
            partial = partials.get(name)
            if partial is None:
                continue
            closure[name] = partial
            pending.append(partial)
    return closure


def _assigned_variable_names(sources: dict[str, str]) -> set[str]:
    assigned: set[str] = set()
    for source in sources.values():
        uncommented = _JINJA_COMMENT_RE.sub("", source)
        assigned.update(match.group("name") for match in _ASSIGNMENT_RE.finditer(uncommented))
    return assigned


def _build_capability_profiles() -> tuple[
    tuple[SessionDrain, tuple[tuple[str, str], ...]],
    ...,
]:
    profiles: list[tuple[SessionDrain, tuple[tuple[str, str], ...]]] = []
    for drain in SessionDrain:
        capabilities, policy_flags = default_caps_and_flags_for_drain(drain)
        variables = capability_template_variables(capabilities, policy_flags)
        profiles.append((drain, tuple(sorted(variables.items()))))
    return tuple(profiles)


_CAPABILITY_PROFILES = _build_capability_profiles()
_CAPABILITY_VARIABLE_NAMES = frozenset(
    name for _drain, profile in _CAPABILITY_PROFILES for name, _value in profile
)


def _branch_scenarios(
    condition_names: set[str],
    *,
    condition_groups: tuple[frozenset[str], ...] | None = None,
) -> tuple[tuple[str, dict[str, str]], ...]:
    optional_names = condition_names - _CAPABILITY_VARIABLE_NAMES
    unknown = optional_names - _BRANCH_VALUES.keys()
    if unknown:
        missing_names = ", ".join(sorted(unknown))
        raise ValueError(f"no realistic render scenario values declared for: {missing_names}")

    all_off = dict.fromkeys(sorted(optional_names), "")
    scenarios: list[tuple[str, dict[str, str]]] = [("baseline", all_off)]
    seen = {tuple(sorted(all_off.items()))}
    path_groups = {
        frozenset(group & optional_names)
        for group in (condition_groups or ())
        if group & optional_names
    }
    path_groups.update(frozenset({name}) for name in optional_names)
    groups = set(path_groups)
    groups.update(left | right for left, right in itertools.combinations(path_groups, 2))
    for group in sorted(groups, key=_group_sort_key):
        scenario_names = sorted(group)
        choices = [("", *_BRANCH_VALUES[name]) for name in scenario_names]
        for values in itertools.product(*choices):
            if not any(values):
                continue
            overrides = dict(all_off)
            overrides.update(zip(scenario_names, values, strict=True))
            if any(
                sum(bool(overrides.get(name, "")) for name in exclusive_group) > 1
                for exclusive_group in _MUTUALLY_EXCLUSIVE_BRANCH_GROUPS
            ):
                continue
            signature = tuple(sorted(overrides.items()))
            if signature in seen:
                continue
            seen.add(signature)
            labels = [
                (f"{name}={value}" if len(_BRANCH_VALUES[name]) > 1 else f"{name}=on")
                for name, value in zip(scenario_names, values, strict=True)
                if value
            ]
            scenarios.append(("+".join(labels), overrides))
    return tuple(scenarios)


def realistic_render_scenarios(
    condition_names: set[str],
) -> tuple[tuple[str, dict[str, str]], ...]:
    return _branch_scenarios(condition_names)


def _profile_scenarios(
    target: _RenderTarget,
    condition_names: set[str],
) -> tuple[tuple[str, dict[str, str]], ...]:
    profiles = _CAPABILITY_PROFILES
    by_drain = {drain: dict(profile) for drain, profile in profiles}
    baseline = by_drain[target.drain]
    scenarios: list[tuple[str, dict[str, str]]] = [(target.drain.value, baseline)]
    if not target.name.startswith("shared/"):
        return tuple(scenarios)

    relevant_names = sorted(condition_names & _CAPABILITY_VARIABLE_NAMES)
    baseline_signature = tuple((name, baseline[name]) for name in relevant_names)
    seen = {baseline_signature}
    for drain, frozen_profile in profiles:
        profile = dict(frozen_profile)
        signature = tuple((name, profile[name]) for name in relevant_names)
        if signature in seen:
            continue
        seen.add(signature)
        scenarios.append((drain.value, profile))
    return tuple(scenarios)


def _target_scenarios(
    target: _RenderTarget,
    condition_names: set[str],
    condition_groups: tuple[frozenset[str], ...],
) -> tuple[tuple[str, dict[str, str]], ...]:
    branches = _branch_scenarios(
        condition_names,
        condition_groups=condition_groups,
    )
    profiles = _profile_scenarios(target, condition_names)
    fixed = target.fixed_scenarios or (("baseline", {}),)

    cases: list[tuple[str, dict[str, str]]] = []
    for profile_index, (profile_name, profile) in enumerate(profiles):
        for branch_index, (branch_name, branch) in enumerate(branches):
            for fixed_index, (fixed_name, fixed_values) in enumerate(fixed):
                variables = dict(profile)
                variables.update(branch)
                variables.update(fixed_values)
                labels: list[str] = []
                if profile_index:
                    labels.append(f"capabilities={profile_name}")
                if branch_index:
                    labels.append(branch_name)
                if fixed_index:
                    labels.append(fixed_name)
                cases.append(("+".join(labels) or "baseline", variables))
    return tuple(cases)


def _duplicated_headings(lines: list[str]) -> list[str]:
    counts: Counter[str] = Counter()
    in_fence = False
    for line in lines:
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if not in_fence and _HEADING_RE.match(line):
            counts[line.strip()] += 1
    return [
        f"duplicated heading (x{count}): {heading!r}"
        for heading, count in counts.items()
        if count > 1
    ]


def _duplicated_paragraphs(rendered: str) -> list[str]:
    counts: Counter[str] = Counter()
    paragraphs = [part for part in re.split(r"\n\s*\n", rendered) if isinstance(part, str)]
    for paragraph in paragraphs:
        normalized = " ".join(paragraph.split())
        if len(normalized) >= _MIN_DUPLICATE_PARAGRAPH_CHARS:
            counts[normalized] += 1
    return [
        f"duplicated paragraph (x{count}): {paragraph[:_DUPLICATION_PREVIEW_CHARS]!r}..."
        for paragraph, count in counts.items()
        if count > 1
    ]


def _blank_and_label_defects(lines: list[str]) -> list[str]:
    defects: list[str] = []
    first_content = 0
    last_content = len(lines)
    while first_content < last_content and not lines[first_content].strip():
        first_content += 1
    while last_content > first_content and not lines[last_content - 1].strip():
        last_content -= 1
    bounded_lines = lines[first_content:last_content]

    blank_run = 0
    longest_run = 0
    in_fence = False
    for line in bounded_lines:
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            blank_run = 0
            continue
        if in_fence:
            continue
        blank_run = blank_run + 1 if line.strip() == "" else 0
        longest_run = max(longest_run, blank_run)
    if longest_run > _MAX_CONSECUTIVE_BLANK_LINES:
        defects.append(f"run of {longest_run} consecutive blank lines")

    unfenced_lines: list[str] = []
    in_fence = False
    for line in bounded_lines:
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if not in_fence:
            unfenced_lines.append(line)
    for current, following in itertools.pairwise(unfenced_lines):
        stripped = current.strip()
        if stripped and stripped.endswith(":") and stripped == following.strip():
            defects.append(f"doubled label line: {stripped!r}")
    return defects


def _internal_template_names(rendered: str) -> list[str]:
    names = sorted({match.group() for match in _TEMPLATE_FILE_RE.finditer(rendered)})
    return [f"names the internal template file {name!r}" for name in names]


def _pointers_without_a_section(lines: list[str], rendered: str) -> list[str]:
    headings = {line.lstrip("#").strip() for line in lines if _HEADING_RE.match(line)}
    pointers = sorted(
        {" ".join(str(match.group(1)).split()) for match in _SECTION_POINTER_RE.finditer(rendered)}
    )
    return [
        f"points to a section that is not in the prompt: {pointer!r}"
        for pointer in pointers
        if pointer not in headings
    ]


def check_rendered_prompt(template_name: str, rendered: str) -> list[str]:
    descriptions = [
        f"unrendered Jinja marker {marker!r} in output"
        for marker in _JINJA_MARKERS
        if marker in rendered
    ]
    lines = rendered.split("\n")
    descriptions.extend(_duplicated_headings(lines))
    descriptions.extend(_duplicated_paragraphs(rendered))
    descriptions.extend(_blank_and_label_defects(lines))
    descriptions.extend(_internal_template_names(rendered))
    if not template_name.startswith("shared/"):
        descriptions.extend(_pointers_without_a_section(lines, rendered))
    return descriptions


def check_template_source(template_name: str, source: str) -> list[str]:
    del template_name
    if _DEPRECATED_WORKER_ROLE_VARIABLE not in source:
        return []
    return [
        f"forbidden deprecated template variable {_DEPRECATED_WORKER_ROLE_VARIABLE!r} in source"
    ]


def _collect_findings() -> list[str]:
    context = TemplateContext.default()
    targets = _render_targets(context)
    all_sources = dict(context.partials)
    all_sources.update({target.name: target.source for target in targets})
    base = _base_variables(all_sources)
    renderer = TemplateRenderer(context.partials)
    partials = dict(context.partials)

    aggregated: dict[tuple[str, str], list[str]] = {}
    for target in targets:
        for description in check_template_source(target.name, target.source):
            aggregated.setdefault((target.name, description), []).append("source")
        closure = _template_source_closure(target.source, partials)
        for partial_name, partial_source in closure.items():
            if partial_name == "__main__":
                continue
            for description in check_template_source(partial_name, partial_source):
                aggregated.setdefault((partial_name, description), []).append("source")
        assigned_names = _assigned_variable_names(closure)
        condition_groups = tuple(
            frozenset(group - assigned_names)
            for group in _conditional_variable_groups(closure)
            if group - assigned_names
        )
        condition_names = set().union(*condition_groups) if condition_groups else set()
        try:
            scenarios = _target_scenarios(
                target,
                condition_names,
                condition_groups,
            )
        except ValueError as exc:
            aggregated.setdefault(
                (target.name, f"scenario matrix invalid: {exc}"),
                [],
            ).append("configuration")
            continue

        for scenario, overrides in scenarios:
            variables = dict(base)
            variables.update(overrides)
            try:
                rendered = renderer.render(target.source, variables)
            except TemplateRenderingError as exc:
                descriptions = [f"rendering failed: {exc}"]
            else:
                descriptions = check_rendered_prompt(target.name, rendered)
            for description in descriptions:
                aggregated.setdefault((target.name, description), []).append(scenario)

    return [
        f"{name} [{', '.join(scenarios)}]: {description}"
        for (name, description), scenarios in sorted(aggregated.items())
    ]


def collect_violations() -> list[str]:
    return _collect_findings()


def main(argv: list[str] | None = None) -> int:
    del argv
    problems = collect_violations()
    if problems:
        sys.stdout.write(f"TEMPLATE RENDER-INTEGRITY AUDIT FAILED: {len(problems)} violation(s)\n")
        sys.stdout.write(str("=" * 72) + "\n")
        for line in problems:
            sys.stdout.write(f"  {line}\n")
        sys.stdout.write("\n")
        sys.stdout.write(
            "Every packaged prompt template must render without unresolved Jinja markers, missing includes, duplicated headings/paragraphs, or doubled label/blank-run defects, and must not reference removed template variables. Fix the template or its realistic scenario mapping.\n"
        )
        return 1
    sys.stdout.write(
        "Template render-integrity audit OK: every packaged top-level template and shared partial rendered across reachable scenarios with no unrendered markers, include failures, duplicated headings/paragraphs, or label/blank-run defects.\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
