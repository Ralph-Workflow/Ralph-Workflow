from __future__ import annotations

import re
from typing import TYPE_CHECKING, Literal

from ralph.mcp.artifacts.design_verdict import (
    DESIGN_VERDICT_ARTIFACT_TYPE,
    normalize_design_verdict_content,
)
from ralph.mcp.artifacts.markdown._diagnostic import Diagnostic
from ralph.mcp.artifacts.markdown._frontmatter_vocabulary import FrontmatterVocabulary
from ralph.mcp.artifacts.markdown._parser import parse_markdown_document
from ralph.mcp.artifacts.markdown._section_rule import SectionRule
from ralph.mcp.artifacts.markdown._spec import Content, MdArtifactSpec
from ralph.mcp.artifacts.markdown.registry import register_spec
from ralph.mcp.multimodal.resources import parse_media_uri

if TYPE_CHECKING:
    from ralph.mcp.artifacts.markdown._document import ParsedDocument
    from ralph.mcp.artifacts.markdown._parsed_section import ParsedSection

_STATUSES: tuple[Literal["pass", "fail", "blocked"], ...] = ("pass", "fail", "blocked")
_JUDGEMENT_TIERS: tuple[Literal["deterministic", "on-demand"], ...] = (
    "deterministic",
    "on-demand",
)
_FINDING_PARTS = 5
_VERDICT_PARTS = 2
_REGION_COORDINATES = 4
_PROVENANCE = "Capture Provenance"
_QUOTED_HANDLE_CHARS = 80
_PROVENANCE_EXAMPLES: dict[str, str] = {
    "run_id": "2026-08-10-001",
    "target": "src/components/header.tsx",
    "before_id": "manifest-before-001",
    "after_id": "manifest-after-001",
    "cell_ids": "cap-001,cap-002",
}
_HANDLE_SOURCES: dict[str, str] = {
    "before_handles": "the pre-change captures",
    "after_handles": "the post-change captures",
}

_SMUGGLE_TERMS: tuple[str, ...] = (
    "doms?",
    "css",
    "stylesheets?",
    "diff(?:s|ing|ed)?",
    "classnames?",
)

_SMUGGLE_COMPOUNDS: tuple[str, ...] = (
    "class names?",
    "class attributes?",
    "inline styles?",
    "style attributes?",
    "style rules?",
    "computed styles?",
)

_SMUGGLE_SOURCE: tuple[str, ...] = (r"sources?(?!\s+of\b)",)

_SMUGGLE_DIRECTIVES: tuple[str, ...] = (
    "(?:read|reads|reading|inspect|inspects|examine|examines|review|reviews"
    "|check|checks|open|opens|grep|greps|walk|walks|trace|traces|look at"
    "|looks at) (?:the |its |their |this |our )?sources?",
)

_SMUGGLE_PATTERN = re.compile(
    r"\b(?:"
    + "|".join(
        phrase.replace(" ", r"[\s-]+")
        for phrase in (
            *_SMUGGLE_TERMS,
            *_SMUGGLE_COMPOUNDS,
            *_SMUGGLE_DIRECTIVES,
            *_SMUGGLE_SOURCE,
        )
    )
    + r")\b",
    re.IGNORECASE,
)
_BLOCKING_SEVERITIES: frozenset[str] = frozenset({"blocker", "major"})


def _required_section(document: ParsedDocument, name: str) -> ParsedSection:
    section = document.section(name)
    if section is None:
        raise ValueError(f"missing required section {name!r}")
    return section


def _one_item(document: ParsedDocument, name: str) -> str:
    section = _required_section(document, name)
    if len(section.items) != 1:
        raise ValueError(f"{name} must contain exactly one item")
    return section.items[0].text


def _provenance_field(section: ParsedSection, field: str) -> str:
    prefix = f"{field}:"
    for line in section.lines:
        if line.text == prefix:
            return ""
        if line.text.startswith(prefix + " "):
            return line.text[len(prefix) + 1 :]
    return ""


def _parse_region(region: str) -> tuple[int, int, int, int] | None:
    parts = region.split(",")
    if len(parts) != _REGION_COORDINATES:
        return None
    parsed: list[int] = []
    for part in parts:
        try:
            value = int(part)
        except ValueError:
            return None
        if value < 0:
            return None
        parsed.append(value)
    return parsed[0], parsed[1], parsed[2], parsed[3]


def _cell_ids_from_provenance(
    provenance: ParsedSection | None,
) -> set[str]:
    if provenance is None:
        return set()
    raw = _provenance_field(provenance, "cell_ids")
    return {entry.strip() for entry in raw.split(",") if entry.strip()}


def _parse_findings(section: ParsedSection) -> list[dict[str, object]]:
    findings: list[dict[str, object]] = []
    for item in section.items:
        parts = item.text.split(" | ", _FINDING_PARTS - 1)
        if len(parts) != _FINDING_PARTS:
            continue
        capture_id, region, dimension, severity, narrative = parts
        findings.append(
            {
                "capture_id": capture_id.strip(),
                "region": region.strip(),
                "dimension": dimension.strip(),
                "severity": severity.strip(),
                "narrative": narrative.strip(),
            }
        )
    return findings


def _handles(section: ParsedSection | None, field: str) -> tuple[str, ...]:
    if section is None:
        return ()
    raw = _provenance_field(section, field)
    return tuple(handle.strip() for handle in raw.split(",") if handle.strip())


def _to_content(document: ParsedDocument) -> Content:
    provenance = _required_section(document, "Capture Provenance")
    run_id = _provenance_field(provenance, "run_id")
    judgement_tier = document.frontmatter.get("judgement_tier")
    target = _provenance_field(provenance, "target")
    before_id = _provenance_field(provenance, "before_id")
    after_id = _provenance_field(provenance, "after_id")
    cell_ids_raw = _provenance_field(provenance, "cell_ids")
    cell_ids = [entry.strip() for entry in cell_ids_raw.split(",") if entry.strip()]
    verdict_id = _provenance_field(provenance, "verdict_id")
    before_handles = _handles(provenance, "before_handles")
    after_handles = _handles(provenance, "after_handles")
    intent = _one_item(document, "Design Intent")
    verdict_text = _one_item(document, "Verdict")
    status, _, summary = verdict_text.partition(" | ")
    findings = _parse_findings(_required_section(document, "Findings"))
    return {
        "run_id": run_id,
        "judgement_tier": judgement_tier,
        "verdict_id": verdict_id or None,
        "target": target,
        "before_id": before_id,
        "after_id": after_id,
        "cell_ids": cell_ids,
        "before_handles": before_handles,
        "after_handles": after_handles,
        "intent": intent,
        "status": status.strip(),
        "summary": summary.strip(),
        "findings": findings,
    }


def _validate_finding(
    item_text: str,
    item_line: int,
    cell_ids: set[str],
) -> tuple[list[Diagnostic], str]:
    diagnostics: list[Diagnostic] = []
    parts = item_text.split(" | ", _FINDING_PARTS - 1)
    if len(parts) != _FINDING_PARTS:
        diagnostics.append(
            Diagnostic(
                item_line,
                "Findings",
                "DV003",
                "finding must use 'capture_id | x,y,w,h | dimension | severity | narrative'",
            )
        )
        return diagnostics, ""
    capture_id = parts[0].strip()
    region = parts[1].strip()
    severity = parts[3].strip()
    if not capture_id:
        diagnostics.append(
            Diagnostic(item_line, "Findings", "DV003", "finding capture_id is empty")
        )
    elif cell_ids and capture_id not in cell_ids:
        diagnostics.append(
            Diagnostic(
                item_line,
                "Findings",
                "DV003",
                f"finding references unknown capture_id {capture_id!r}; "
                "every capture_id must appear in '## Capture Provenance' cell_ids "
                "so downstream consumers can resolve the rendered cell",
            )
        )
    if _parse_region(region) is None:
        diagnostics.append(
            Diagnostic(
                item_line,
                "Findings",
                "DV004",
                "finding region must use non-negative 'x,y,w,h' integer shape",
            )
        )
    if not severity:
        diagnostics.append(
            Diagnostic(
                item_line,
                "Findings",
                "DV005",
                "finding severity is empty; use one of blocker/major/minor/info",
            )
        )
    return diagnostics, severity


def _validate_verdict(
    verdict_text: str,
    verdict_line: int,
    severities: list[str],
) -> list[Diagnostic]:
    verdict_parts = verdict_text.split(" | ", 1)
    status = verdict_parts[0].strip() if verdict_parts else ""
    if len(verdict_parts) != _VERDICT_PARTS or status not in _STATUSES:
        return [
            Diagnostic(
                verdict_line,
                "Verdict",
                "SPEC010",
                "verdict must use 'status | summary' with status pass, fail or blocked, for "
                "example `- [V-1] pass | Buttons align on desktop (cap-001).`",
            )
        ]
    has_blocking = any(severity in _BLOCKING_SEVERITIES for severity in severities)
    if status == "pass" and has_blocking:
        return [
            Diagnostic(
                verdict_line,
                "Verdict",
                "DV006",
                "verdict 'pass' but findings include blocker/major severity; "
                "a passing verdict cannot coexist with blocking findings",
            )
        ]
    if status == "fail" and severities and not has_blocking:
        return [
            Diagnostic(
                verdict_line,
                "Verdict",
                "DV007",
                "verdict 'fail' but findings contain no blocker/major severity; "
                "a failing verdict requires at least one blocking finding",
            )
        ]
    return []


def _validate_intent(intent_text: str, intent_line: int) -> list[Diagnostic]:
    seen: list[str] = []
    for match in _SMUGGLE_PATTERN.finditer(intent_text):
        phrase = " ".join(match.group(0).lower().split())
        if phrase not in seen:
            seen.append(phrase)
    return [
        Diagnostic(
            intent_line,
            "Design Intent",
            "DV008",
            f"intent smuggles forbidden phrase {phrase!r}; "
            "design_verdict review is a visual check and the intent "
            "must not pivot into a source/diff/DOM/CSS/class/style "
            "reading task",
        )
        for phrase in seen
    ]


def _short(handle: str) -> str:
    return handle if len(handle) <= _QUOTED_HANDLE_CHARS else f"{handle[:_QUOTED_HANDLE_CHARS]}..."


def _validate_provenance(section: ParsedSection) -> list[Diagnostic]:
    diagnostics = [
        Diagnostic(
            section.line,
            _PROVENANCE,
            "SPEC010",
            f"'{field}:' is missing or empty; write it as a line of '## {_PROVENANCE}', "
            f"for example `{field}: {example}`",
        )
        for field, example in _PROVENANCE_EXAMPLES.items()
        if not _provenance_field(section, field).strip(", ")
    ]
    diagnostics.extend(
        Diagnostic(
            section.line,
            _PROVENANCE,
            "SPEC010",
            f"'{field}:' holds {_short(handle)!r}, which is not a ralph://media/{{artifact_id}} URI; "
            "a file path or hash does not count",
        )
        for field in _HANDLE_SOURCES
        for handle in _handles(section, field)
        if parse_media_uri(handle) is None
    )
    return diagnostics


def active_run_diagnostics(content: str) -> list[Diagnostic]:
    document, found = parse_markdown_document(content)
    if not document.frontmatter or any(item.rule_id == "MD007" for item in found):
        return []
    provenance = document.section(_PROVENANCE)
    line = 1 if provenance is None else provenance.line
    diagnostics: list[Diagnostic] = []
    if not document.frontmatter.get("judgement_tier"):
        diagnostics.append(
            Diagnostic(
                1,
                None,
                "DV010",
                "design verdict must declare judgement_tier in the frontmatter: write "
                "`judgement_tier: on-demand` for a vision review of real captures, or "
                "`judgement_tier: deterministic` for fixture-only machinery tests",
            )
        )
    if provenance is None or not _provenance_field(provenance, "verdict_id"):
        diagnostics.append(
            Diagnostic(
                line,
                _PROVENANCE,
                "DV011",
                f"design verdict must declare a non-empty verdict_id in '## {_PROVENANCE}'; "
                "choose a name for this review, for example `verdict_id: verdict-001`",
            )
        )
    diagnostics.extend(
        Diagnostic(
            line,
            _PROVENANCE,
            "DV012",
            f"design verdict requires non-empty {field} in '## {_PROVENANCE}': write "
            f"`{field}: ralph://media/<artifact_id>` with the `uri` the media capture tool "
            f"returned for {source}, comma-separated when there are several. before_id, "
            "after_id, file paths and hashes do not replace it, and an invented id is not "
            "evidence: without such a capture, name the missing review in the "
            "development_result",
        )
        for field, source in _HANDLE_SOURCES.items()
        if not _handles(provenance, field)
    )
    return diagnostics


def _validate_document(document: ParsedDocument) -> list[Diagnostic]:
    diagnostics: list[Diagnostic] = []
    provenance = document.section(_PROVENANCE)
    if provenance is not None:
        diagnostics.extend(_validate_provenance(provenance))
    cell_ids = _cell_ids_from_provenance(provenance)
    severities: list[str] = []
    findings_section = document.section("Findings")
    if findings_section is not None:
        for item in findings_section.items:
            finding_diagnostics, severity = _validate_finding(item.text, item.line, cell_ids)
            diagnostics.extend(finding_diagnostics)
            if severity:
                severities.append(severity)
    verdict_section = document.section("Verdict")
    if verdict_section is not None and len(verdict_section.items) == 1:
        diagnostics.extend(
            _validate_verdict(
                verdict_section.items[0].text, verdict_section.items[0].line, severities
            )
        )
    intent_section = document.section("Design Intent")
    if intent_section is not None and intent_section.items:
        diagnostics.extend(
            _validate_intent(intent_section.items[0].text, intent_section.items[0].line)
        )
    return diagnostics


def _normalize(content: dict[str, object]) -> dict[str, object]:
    return normalize_design_verdict_content(content)


DESIGN_VERDICT_SPEC = MdArtifactSpec(
    artifact_type=DESIGN_VERDICT_ARTIFACT_TYPE,
    required_frontmatter=frozenset({"type"}),
    closed_frontmatter={
        "type": FrontmatterVocabulary((DESIGN_VERDICT_ARTIFACT_TYPE,), "DV001"),
        "status": FrontmatterVocabulary(_STATUSES, "DV002"),
        "judgement_tier": FrontmatterVocabulary(_JUDGEMENT_TIERS, "DV009"),
    },
    sections={
        "Capture Provenance": SectionRule(required=True, allow_body=True),
        "Design Intent": SectionRule(require_items=True, max_items=1, allow_body=True),
        "Verdict": SectionRule(require_items=True, max_items=1, allow_body=True),
        "Findings": SectionRule(required=True, allow_body=True),
    },
    to_content=_to_content,
    normalize_content=_normalize,
    validate_document=_validate_document,
    body_rules_read_frontmatter=False,
    allow_unknown_frontmatter=True,
    allow_unknown_sections=True,
)

register_spec(DESIGN_VERDICT_SPEC)

__all__ = ["DESIGN_VERDICT_SPEC", "active_run_diagnostics"]
