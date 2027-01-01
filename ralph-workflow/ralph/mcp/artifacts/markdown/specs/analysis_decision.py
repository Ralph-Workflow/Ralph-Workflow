from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ralph.mcp.artifacts.markdown import MdArtifactSpec, SectionRule
from ralph.mcp.artifacts.markdown._diagnostic import Diagnostic
from ralph.mcp.artifacts.markdown._frontmatter_vocabulary import FrontmatterVocabulary
from ralph.mcp.artifacts.markdown._labelled_fields import (
    labelled_fields,
    text_before,
    without_full_stop,
)
from ralph.mcp.artifacts.markdown.registry import register_spec
from ralph.mcp.artifacts.typed_artifacts import normalize_analysis_decision_content

if TYPE_CHECKING:
    from ralph.mcp.artifacts.markdown._document import ParsedDocument
    from ralph.mcp.artifacts.markdown._parsed_item import ParsedItem

_ANALYSIS_TYPES = (
    "planning_analysis_decision",
    "development_analysis_decision",
    "review_analysis_decision",
    "policy_remediation_analysis_decision",
)
_VERIFICATION_TYPES = frozenset(_ANALYSIS_TYPES) - {"review_analysis_decision"}
_STATUSES = ("completed", "request_changes", "failed")
_POLICY_REVIEW = "policy_remediation_analysis_decision"
_POLICY_STATUSES = (*_STATUSES, "open_points")
_POINT_ID_PATTERN = re.compile(r"OP-[1-9][0-9]*")
_SAME_POINT_PATTERN = re.compile(r"\[?(OP-[1-9][0-9]*)\]?")
_POINT_LABELS = ("Kind:", "State:", "Now passes:", "Still fails:", "Same as:")
_POINT_STATES = frozenset({"caught", "repaired", "open"})
_PLACEHOLDER = re.compile(r"<[^<>]*>")
_KINDS_CLOSED_BY_A_CORRECTION = frozenset({"wrong_statement", "repeated_check"})
_FINDING_TARGET_PATTERN = re.compile(r"(?:Step:\s*)?\[(S-[1-9][0-9]*)\]|Plan-level:", re.IGNORECASE)
_STEP_REFERENCE_PATTERN = re.compile(r"Step:\s*\[(S-[1-9][0-9]*)\]")
_REQUIRED_VERDICT_FIELDS = (
    "Criterion:",
    "Expected observation:",
    "Verdict:",
    "Evidence:",
    "Location:",
)
_PLANNING_VERDICT_FIELDS = (*_REQUIRED_VERDICT_FIELDS, "Cost:")
_VERDICT_PATTERN = re.compile(r"Verdict:\s*(met|not met|not evaluable)(?:\.|$)", re.IGNORECASE)
_REQUIRED_FINDING_FIELDS = tuple(
    field for field in _REQUIRED_VERDICT_FIELDS if field != "Criterion:"
)


def _finding_fields_complete(text: str) -> bool:
    has_subject = "Criterion:" in text or _PLAN_REFERENCE_PATTERN.search(text) is not None
    return has_subject and all(field in text for field in _REQUIRED_FINDING_FIELDS)


def _has_finding_target(text: str) -> bool:
    return (
        _FINDING_TARGET_PATTERN.search(text) is not None
        or _PLAN_REFERENCE_PATTERN.search(text) is not None
    )


def _extract_verdict(text: str) -> str | None:
    match = _VERDICT_PATTERN.search(text)
    if match is None:
        return None
    value = match.group(1)
    return value.casefold() if isinstance(value, str) else None


_PLAN_REFERENCE_PATTERN = re.compile(r"Plan reference:\s*\[[^\]]+\]", re.IGNORECASE)
_VERIFICATION_ID_PATTERNS = {
    "planning_analysis_decision": re.compile(r"PA-[0-9]+"),
    "policy_remediation_analysis_decision": re.compile(r"PR-[0-9]+"),
}


_CRITERION_WORDS = re.compile(
    r"Criterion:|Expected observation:|\b(?:guard|command)s?\b|\bfact\b", re.IGNORECASE
)


def _judges_a_fact(text: str) -> bool:
    in_criterion = False
    for word in _CRITERION_WORDS.finditer(text):
        named = word.group().casefold()
        if named == "fact" and in_criterion:
            return True
        in_criterion = named == "criterion:"
    return False


def _is_unproven_policy_fact(artifact_type: str, text: str) -> bool:
    return (
        artifact_type == "policy_remediation_analysis_decision"
        and _extract_verdict(text) == "not evaluable"
        and _judges_a_fact(text)
    )


def _item_texts(document: ParsedDocument, section_name: str) -> list[str]:
    section = document.section(section_name)
    if section is None:
        return []
    return [item.text for item in section.items]


def _earlier_items(document: ParsedDocument) -> tuple[ParsedItem, ...]:
    section = document.section("Earlier Points")
    if section is None or document.frontmatter["type"] != _POLICY_REVIEW:
        return ()
    return section.items


def _point_fields(item: ParsedItem) -> dict[str, str] | None:
    text = " ".join(item.text.split())
    head = text_before("Evidence:", text)
    if head is None:
        return None
    before, fields = labelled_fields(head, _POINT_LABELS)
    evidence = text[len(head) + len("Evidence:") :].strip()
    state = without_full_stop(fields.get("State:", "")).casefold()
    kind = without_full_stop(fields.get("Kind:", "")).strip("` ").casefold()
    unreadable = before or not evidence or ("Kind:" in fields and not kind)
    if unreadable or state not in _POINT_STATES:
        return None
    return {**fields, "Kind:": kind, "State:": state, "Evidence:": evidence}


def _says_something(field: str) -> bool:
    return any(character.isalnum() for character in _PLACEHOLDER.sub("", field))


def _same_point(fields: dict[str, str]) -> str:
    named = _SAME_POINT_PATTERN.fullmatch(without_full_stop(fields.get("Same as:", "")))
    return "" if named is None else str(named.group(1))


def _closes(fields: dict[str, str]) -> bool:
    kind, state = fields["Kind:"], fields["State:"]
    if kind in {"", "escape"}:
        return state == "caught"
    if kind == "false_alarm":
        shown = (fields.get(label, "") for label in ("Now passes:", "Still fails:"))
        return state != "open" and all(_says_something(field) for field in shown)
    if kind == "duplicate":
        return state != "open" and bool(_same_point(fields))
    return state != "open" and kind in _KINDS_CLOSED_BY_A_CORRECTION


def _judged_point(item: ParsedItem) -> dict[str, str]:
    fields = _point_fields(item)
    if fields is None:
        return {"id": item.identifier, "state": "open", "evidence": item.text.strip()}
    return {
        "id": item.identifier,
        "state": fields["State:"] if _closes(fields) else "open",
        "evidence": fields["Evidence:"],
        "kind": fields["Kind:"],
        "same_as": _same_point(fields),
    }


def _claims_more_than_it_shows(item: ParsedItem) -> bool:
    fields = _point_fields(item)
    return fields is not None and fields["State:"] != "open" and not _closes(fields)


def _has_open_earlier_point(document: ParsedDocument) -> bool:
    return any(_judged_point(item)["state"] == "open" for item in _earlier_items(document))


def _validate_earlier_points(document: ParsedDocument) -> list[Diagnostic]:
    found = [
        (
            item.line,
            "write an earlier point as '- [OP-3] State: caught. Evidence: <seed and both exit "
            "codes>', or 'State: open' unless it is closed",
        )
        for item in _earlier_items(document)
        if _POINT_ID_PATTERN.fullmatch(item.identifier) is None or _point_fields(item) is None
    ]
    found.extend(
        (
            item.line,
            f"[{item.identifier}] stays open. An escape closes with 'State: caught', a "
            "wrong_statement or repeated_check with 'State: repaired', a duplicate also names "
            "the other point, as in 'Kind: duplicate. State: repaired. Same as: [OP-3]. "
            "Evidence: <...>', and a false alarm needs both fields, as in 'Kind: false_alarm. "
            "State: repaired. Now passes: <input, exit code>. Still fails: <violation of the "
            "same rule, exit code>. Evidence: <...>', filled in. Spell the kinds like that",
        )
        for item in _earlier_items(document)
        if _claims_more_than_it_shows(item)
    )
    if document.frontmatter["status"] == "completed" and _has_open_earlier_point(document):
        found.append(
            (
                1,
                "status 'completed' needs every earlier point to be closed; use 'open_points', "
                "or 'request_changes' for a point that was sent back",
            )
        )
    return [Diagnostic(line, "Earlier Points", "ANALYSIS022", text) for line, text in found]


def _finding_target(text: str) -> str | None:
    if "Plan-level:" in text:
        return "plan-level"
    match = _STEP_REFERENCE_PATTERN.search(text)
    return None if match is None else match.group(1)


def _to_content(document: ParsedDocument) -> dict[str, object]:
    if document.frontmatter["type"] == "development_analysis_decision":
        content = _to_content_development(document)
        content["type"] = "development_analysis_decision"
        return content
    shortfall_section = document.section("What Came Up Short")
    shortfall_items = () if shortfall_section is None else shortfall_section.items
    verdict_section = document.section("Criterion Verdicts")
    verdict_items = () if verdict_section is None else verdict_section.items
    how_to_fix = document.section("How To Fix")
    finding_targets: dict[str, str] = {}
    for item in shortfall_items:
        target = _finding_target(item.text)
        if target is not None:
            finding_targets[item.identifier] = target
    if document.frontmatter["type"] == "planning_analysis_decision":
        for item in verdict_items:
            target = _finding_target(item.text)
            if target is not None:
                finding_targets.setdefault(item.identifier, target)
    summary_items = _item_texts(document, "Summary")
    points = (
        {
            "open_points": _item_texts(document, "Open Points"),
            "earlier_points": [_judged_point(item) for item in _earlier_items(document)],
        }
        if document.frontmatter["type"] == _POLICY_REVIEW
        else {}
    )
    return {
        **points,
        "status": document.frontmatter["status"],
        "summary": summary_items[0] if summary_items else "",
        "what_came_up_short": [item.text for item in shortfall_items],
        "finding_ids": [item.identifier for item in shortfall_items],
        "finding_targets": finding_targets,
        "criterion_verdicts": [item.text for item in verdict_items],
        "criterion_verdict_ids": [item.identifier for item in verdict_items],
        "how_to_fix": []
        if how_to_fix is None
        else [f"{item.identifier}: {item.text}" for item in how_to_fix.items],
    }


def _to_content_development(document: ParsedDocument) -> dict[str, object]:
    summary_items = _item_texts(document, "Summary")
    summary = summary_items[0] if summary_items else ""
    return {
        "status": document.frontmatter["status"],
        "summary": summary,
        "what_came_up_short": [],
        "finding_ids": [],
        "finding_targets": {},
        "criterion_verdicts": [],
        "criterion_verdict_ids": [],
        "how_to_fix": [],
    }


def _normalize(content: dict[str, object]) -> dict[str, object]:
    if (
        content.get("status") == "development_analysis_decision"
        or content.get("type") == "development_analysis_decision"
    ):
        return _normalize_development(content)
    return normalize_analysis_decision_content(content)


def _normalize_development(content: dict[str, object]) -> dict[str, object]:
    raw_status = content.get("status")
    if not isinstance(raw_status, str) or raw_status not in _STATUSES:
        raise ValueError(f"status must be one of {list(_STATUSES)!r}")
    return {
        "type": "development_analysis_decision",
        "status": raw_status,
        "summary": content.get("summary", "") or "",
    }


def _validation_diagnostic(item_line: int, section: str, rule_id: str, message: str) -> Diagnostic:
    return Diagnostic(item_line, section, rule_id, message)


def _validate_verification_verdicts(document: ParsedDocument) -> list[Diagnostic]:
    artifact_type = document.frontmatter["type"]
    status = document.frontmatter["status"]
    verdict_section = document.section("Criterion Verdicts")
    verdict_items = () if verdict_section is None else verdict_section.items
    diagnostics: list[Diagnostic] = []
    if not verdict_items:
        if (
            status in {"request_changes", "open_points"}
            and _has_open_earlier_point(document)
            and not _item_texts(document, "What Came Up Short")
            and not _item_texts(document, "Open Points")
        ):
            return diagnostics
        diagnostics.append(
            _validation_diagnostic(
                1 if verdict_section is None else verdict_section.line,
                "Criterion Verdicts",
                "ANALYSIS006",
                "verification decisions require a non-empty Criterion Verdicts section",
            )
        )
        return diagnostics

    identifier_pattern = _VERIFICATION_ID_PATTERNS[artifact_type]
    for item in verdict_items:
        if identifier_pattern.fullmatch(item.identifier) is None:
            diagnostics.append(
                _validation_diagnostic(
                    item.line,
                    "Criterion Verdicts",
                    "ANALYSIS010",
                    f"criterion verdict IDs for {artifact_type} must use its numeric phase ID pattern",
                )
            )
        required_fields = (
            _PLANNING_VERDICT_FIELDS
            if artifact_type == "planning_analysis_decision"
            else _REQUIRED_VERDICT_FIELDS
        )
        if any(field not in item.text for field in required_fields):
            missing_cost = "Cost:" in required_fields and "Cost:" not in item.text
            diagnostics.append(
                _validation_diagnostic(
                    item.line,
                    "Criterion Verdicts",
                    "ANALYSIS005",
                    "criterion verdict must include Criterion:, Expected observation:, Verdict:, Evidence:, Location:"
                    + (", and Cost: for planning_analysis_decision" if missing_cost else ""),
                )
            )
            continue
        match = _VERDICT_PATTERN.search(item.text)
        if match is None:
            diagnostics.append(
                _validation_diagnostic(
                    item.line,
                    "Criterion Verdicts",
                    "ANALYSIS008",
                    "criterion verdict must be exactly met, not met, or not evaluable",
                )
            )
            continue
        matched_verdict = match.group(1)
        if not isinstance(matched_verdict, str):
            continue
        verdict = matched_verdict.casefold()
        _before, cited = labelled_fields(item.text, ("Evidence:", "Location:"))
        if not cited.get("Evidence:"):
            diagnostics.append(
                _validation_diagnostic(
                    item.line,
                    "Criterion Verdicts",
                    "ANALYSIS009",
                    "criterion verdict must cite non-empty Evidence:",
                )
            )
        _before, located = labelled_fields(item.text, ("Location:",))
        if not located.get("Location:", "").rstrip("."):
            diagnostics.append(
                _validation_diagnostic(
                    item.line,
                    "Criterion Verdicts",
                    "ANALYSIS013",
                    "criterion verdict must cite a non-empty Location:",
                )
            )
        if _is_unproven_policy_fact(artifact_type, item.text):
            diagnostics.append(
                _validation_diagnostic(
                    item.line,
                    "Criterion Verdicts",
                    "ANALYSIS020",
                    "a fact is 'not met' when it is vague or contradicted; when you can neither confirm nor contradict it, leave it out and name its key in the Summary; when a guard rail or command enforces it, judge that instead and start Criterion: with 'guard rail' or 'command'",
                )
            )
            continue
        if status == "completed" and verdict != "met":
            diagnostics.append(
                _validation_diagnostic(
                    item.line,
                    "Criterion Verdicts",
                    "ANALYSIS012",
                    "a completed verification decision requires every criterion verdict to be 'met'",
                )
            )
        if verdict == "not evaluable" and status != "failed":
            diagnostics.append(
                _validation_diagnostic(
                    item.line,
                    "Criterion Verdicts",
                    "ANALYSIS007",
                    "a 'not evaluable' criterion verdict requires status 'failed'",
                )
            )
        if artifact_type == "planning_analysis_decision" and not _has_finding_target(item.text):
            diagnostics.append(
                _validation_diagnostic(
                    item.line,
                    "Criterion Verdicts",
                    "ANALYSIS004",
                    "planning criterion verdict must identify 'Step: [S-n]', 'Plan-level:', or a 'Plan reference: [<stable id>]'",
                )
            )
        if (
            artifact_type == "planning_analysis_decision"
            and status != "completed"
            and ("Proposed revision:" not in item.text)
        ):
            diagnostics.append(
                _validation_diagnostic(
                    item.line,
                    "Criterion Verdicts",
                    "ANALYSIS019",
                    "planning criterion verdict must include a concrete 'Proposed revision:' the planner can apply or rebut",
                )
            )
    return diagnostics


def _validate_open_points(document: ParsedDocument) -> list[Diagnostic]:
    section = document.section("Open Points")
    items = () if section is None else section.items
    line = 1 if section is None else section.line
    status = document.frontmatter["status"]
    found: list[tuple[int, str, str]] = []
    if status == "open_points" and not items and not _has_open_earlier_point(document):
        found.append((line, "ANALYSIS022", "status 'open_points' requires a non-empty Open Points"))
    if status == "completed" and section is not None:
        found.append(
            (
                line,
                "ANALYSIS002",
                "status 'completed' is an approval and must omit Open Points; use 'open_points'",
            )
        )
    verdict_section = document.section("Criterion Verdicts")
    verdicts = {
        item.identifier: _extract_verdict(item.text)
        for item in (() if verdict_section is None else verdict_section.items)
    }
    short_section = document.section("What Came Up Short")
    if status == "open_points" and short_section is not None:
        found.append(
            (
                short_section.line,
                "ANALYSIS002",
                "status 'open_points' sends nothing back and must omit What Came Up Short; what "
                "must be repaired now needs 'request_changes'",
            )
        )
    short = {item.identifier for item in (() if short_section is None else short_section.items)}
    for item in items:
        if not _finding_fields_complete(item.text):
            found.append(
                (
                    item.line,
                    "ANALYSIS005",
                    "an open point needs Criterion:, Expected observation:, Verdict:, Evidence: "
                    "with its seed, and Location:",
                )
            )
        elif verdicts.get(item.identifier) != "not met" or _extract_verdict(item.text) != "not met":
            found.append(
                (
                    item.line,
                    "ANALYSIS014",
                    "each Open Points item must mirror a 'not met' criterion verdict by its ID",
                )
            )
        if item.identifier in short:
            found.append(
                (
                    item.line,
                    "ANALYSIS014",
                    "an item is either sent back in What Came Up Short or an open point, not both",
                )
            )
    return [Diagnostic(at, "Open Points", rule, message) for at, rule, message in found]


def _validate_decision_contract(document: ParsedDocument) -> list[Diagnostic]:
    diagnostics = _validate_findings(document)
    if document.frontmatter["type"] == _POLICY_REVIEW:
        diagnostics.extend(_validate_open_points(document))
        diagnostics.extend(_validate_earlier_points(document))
    return diagnostics


def _open_point_ids(document: ParsedDocument) -> frozenset[str]:
    section = document.section("Open Points")
    if section is None or document.frontmatter["type"] != _POLICY_REVIEW:
        return frozenset()
    return frozenset(item.identifier for item in section.items)


def _validate_findings(document: ParsedDocument) -> list[Diagnostic]:
    artifact_type = document.frontmatter["type"]
    status = document.frontmatter["status"]
    if artifact_type == "development_analysis_decision":
        return []
    what_section = document.section("What Came Up Short")
    fix_section = document.section("How To Fix")
    if artifact_type in _VERIFICATION_TYPES:
        diagnostics = _validate_verification_verdicts(document)
        if fix_section is not None:
            diagnostics.append(
                _validation_diagnostic(
                    fix_section.line,
                    "How To Fix",
                    "ANALYSIS011",
                    "verification decisions must omit How To Fix; remedies are inline in the verdict's 'Proposed revision:' (planning) or 'Remaining work:' (policy remediation) field on the next pass, so a separate remediation section would split one rule across two places",
                )
            )
    else:
        diagnostics = []

    if status == "completed":
        if what_section is not None:
            diagnostics.append(
                _validation_diagnostic(
                    what_section.line,
                    what_section.name,
                    "ANALYSIS002",
                    "status 'completed' must omit What Came Up Short; known gaps require a non-completed status",
                )
            )
        if artifact_type == "review_analysis_decision" and fix_section is not None:
            diagnostics.append(
                _validation_diagnostic(
                    fix_section.line,
                    fix_section.name,
                    "ANALYSIS002",
                    "status 'completed' must omit both remediation sections; known gaps require a non-completed status",
                )
            )
        return diagnostics

    if status not in {"request_changes", "failed", "open_points"}:
        return diagnostics
    what_items = () if what_section is None else what_section.items
    diagnostics.extend(
        [
            _validation_diagnostic(
                1 if what_section is None else what_section.line,
                "What Came Up Short",
                "ANALYSIS003",
                "non-completed decisions require a non-empty What Came Up Short section",
            )
        ]
        if not what_items
        and status != "open_points"
        and not (status == "request_changes" and _has_open_earlier_point(document))
        else []
    )
    if artifact_type in _VERIFICATION_TYPES:
        diagnostics.extend(
            _validation_diagnostic(
                item.line,
                "What Came Up Short",
                "ANALYSIS005",
                "verification finding must identify Criterion: (or a Plan reference:) and include Expected observation:, Verdict:, Evidence:, and Location:",
            )
            for item in what_items
            if not _finding_fields_complete(item.text)
        )
        diagnostics.extend(
            _validation_diagnostic(
                item.line,
                "What Came Up Short",
                "ANALYSIS007",
                "a 'not evaluable' verification verdict requires status 'failed'",
            )
            for item in what_items
            if "verdict: not evaluable" in item.text.casefold() and status != "failed"
        )
    if artifact_type == "planning_analysis_decision":
        diagnostics.extend(
            _validation_diagnostic(
                item.line,
                "What Came Up Short",
                "ANALYSIS004",
                "planning request_changes finding must identify its affected target as 'Step: [S-n]', 'Plan-level:', or a 'Plan reference: [<stable id>]'",
            )
            for item in what_items
            if not _has_finding_target(item.text)
        )
        diagnostics.extend(
            _validation_diagnostic(
                item.line,
                "What Came Up Short",
                "ANALYSIS019",
                "planning finding must include a concrete 'Proposed revision:' the planner can apply or rebut",
            )
            for item in what_items
            if "Proposed revision:" not in item.text
        )
    if artifact_type in _VERIFICATION_TYPES:
        verdict_section = document.section("Criterion Verdicts")
        if verdict_section is not None:
            verdict_items = verdict_section.items
            open_ids = _open_point_ids(document)
            verdict_by_id = {item.identifier: item.text for item in verdict_items}
            shortfall_by_id = {item.identifier: item.text for item in what_items}
            diagnostics.extend(
                _validation_diagnostic(
                    item.line,
                    "Criterion Verdicts",
                    "ANALYSIS014",
                    "each non-met criterion verdict must have a matching localized What Came Up Short item",
                )
                for item in verdict_items
                if "verdict: not met" in item.text.casefold()
                and all(field in item.text for field in _REQUIRED_VERDICT_FIELDS)
                and item.identifier not in shortfall_by_id
                and item.identifier not in open_ids
            )
            diagnostics.extend(
                _validation_diagnostic(
                    item.line,
                    "What Came Up Short",
                    "ANALYSIS014",
                    "each What Came Up Short item must mirror a non-met criterion verdict",
                )
                for item in what_items
                if _finding_fields_complete(item.text) and item.identifier not in verdict_by_id
            )
            shortfall_item_by_id = {item.identifier: item for item in what_items}
            diagnostics.extend(
                _validation_diagnostic(
                    shortfall_item_by_id[v_item.identifier].line,
                    "What Came Up Short",
                    "ANALYSIS018",
                    "a What Came Up Short item's Verdict must match its mirrored Criterion Verdict",
                )
                for v_item in verdict_items
                if v_item.identifier in shortfall_item_by_id
                and _extract_verdict(v_item.text) is not None
                and _extract_verdict(shortfall_item_by_id[v_item.identifier].text) is not None
                and _extract_verdict(v_item.text)
                != _extract_verdict(shortfall_item_by_id[v_item.identifier].text)
            )
    elif artifact_type == "review_analysis_decision":
        fix_items = () if fix_section is None else fix_section.items
        what_ids = {item.identifier for item in what_items}
        fix_ids = {item.identifier for item in fix_items}
        diagnostics.extend(
            _validation_diagnostic(
                item.line,
                "What Came Up Short",
                "ANALYSIS003",
                "What Came Up Short item has no matching How To Fix item",
            )
            for item in what_items
            if item.identifier not in fix_ids
        )
        diagnostics.extend(
            _validation_diagnostic(
                item.line,
                "How To Fix",
                "ANALYSIS003",
                "How To Fix item has no matching What Came Up Short item",
            )
            for item in fix_items
            if item.identifier not in what_ids
        )
    return diagnostics


def _spec(artifact_type: str) -> MdArtifactSpec:
    return MdArtifactSpec(
        artifact_type=artifact_type,
        required_frontmatter=frozenset({"type", "status"}),
        closed_frontmatter={
            "type": FrontmatterVocabulary((artifact_type,), "ANALYSIS001"),
            "status": FrontmatterVocabulary(
                _POLICY_STATUSES if artifact_type == _POLICY_REVIEW else _STATUSES
            ),
        },
        sections={
            "Summary": SectionRule(require_items=True, max_items=1, allow_body=True),
            "What Came Up Short": SectionRule(required=False, allow_body=True),
            "Criterion Verdicts": SectionRule(required=False, allow_body=True),
            **(
                {
                    "Earlier Points": SectionRule(required=False, require_items=True),
                    "Open Points": SectionRule(required=False, allow_body=True),
                }
                if artifact_type == _POLICY_REVIEW
                else {}
            ),
            "How To Fix": SectionRule(required=False, allow_body=True),
        },
        to_content=_to_content,
        normalize_content=_normalize,
        validate_document=_validate_decision_contract,
        allow_unknown_frontmatter=True,
        allow_unknown_sections=True,
    )


def _spec_development() -> MdArtifactSpec:
    return MdArtifactSpec(
        artifact_type="development_analysis_decision",
        required_frontmatter=frozenset({"type", "status"}),
        closed_frontmatter={
            "type": FrontmatterVocabulary(("development_analysis_decision",), "ANALYSIS001"),
            "status": FrontmatterVocabulary(_STATUSES),
        },
        sections={},
        to_content=_to_content,
        normalize_content=_normalize,
        allow_unknown_frontmatter=True,
        allow_unknown_sections=True,
        structured_body=lambda document: False,
    )


ANALYSIS_DECISION_SPECS = tuple(
    _spec_development()
    if artifact_type == "development_analysis_decision"
    else _spec(artifact_type)
    for artifact_type in _ANALYSIS_TYPES
)

for _specification in ANALYSIS_DECISION_SPECS:
    register_spec(_specification)


__all__ = ["ANALYSIS_DECISION_SPECS"]
