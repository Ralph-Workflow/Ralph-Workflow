from __future__ import annotations

import re
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final
from urllib.parse import urlparse

from ralph.project_policy import evidence, markers, starters
from ralph.project_policy._guard_inventory import (
    _check_guard_inventory,
    _parse_guard_inventory,
)
from ralph.project_policy._scanners import (
    _LANG_LINE_RE,
    _MANDATORY_GATE_FILES,
    _REVIEW_LINE_RE,
    _REVIEW_VALUE_RE,
    _check_individual_pendings,
    _citation_blocks,
    _command_first_token,
    _command_is_approved,
    _command_raw_lines,
    _command_values,
    _contains_placeholder,
    _fact_lines,
    _headings,
    _inapplicable_lines,
    _inapplicable_raw_lines,
    _lang_blocks,
    _pending_raw_lines,
    _pending_values,
)
from ralph.project_policy.models import PolicyFinding
from ralph.visual.policy_facts import (
    DESIGN_SYSTEM_POLICY_RELPATH,
    capture_command_problem,
    design_target_problem,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.language_detector.models import ProjectStack
    from ralph.workspace.protocol import Workspace


_CITATION_PATH_WORKSPACE: list[Workspace | None] = [None]


def _default_freshness_clock() -> date:
    return datetime.now(UTC).date()


_FRESHNESS_CLOCK: list[Callable[[], date]] = [_default_freshness_clock]


def set_research_freshness_clock(clock_fn: Callable[[], date] | None) -> None:
    if clock_fn is None:
        _FRESHNESS_CLOCK[0] = _default_freshness_clock
    else:
        _FRESHNESS_CLOCK[0] = clock_fn


def get_research_freshness_clock() -> Callable[[], date]:
    return _FRESHNESS_CLOCK[0]


def _check_citation_freshness(
    fields: dict[str, str], index: int, *, path: str, filename: str
) -> list[PolicyFinding]:
    raw = fields.get("review date")
    if not raw:
        return []
    try:
        review_date = date.fromisoformat(raw)
    except ValueError:
        return []
    current_date = _FRESHNESS_CLOCK[0]()
    age_days = (current_date - review_date).days
    if age_days > markers.RESEARCH_FRESHNESS_MAX_DAYS:
        return [
            PolicyFinding(
                requirement_id=f"{markers.RESEARCH_FRESHNESS_FINDING_ID}:{filename}:block-{index}",
                path=path,
                missing_evidence=(
                    f"Research basis citation {index} review date {raw} is {age_days} "
                    f"days old (exceeds {markers.RESEARCH_FRESHNESS_MAX_DAYS} days freshness budget)"
                ),
                required_outcome=(
                    f"review and re-verify citation {index} and update its `review date` to within "
                    f"{markers.RESEARCH_FRESHNESS_MAX_DAYS} days"
                ),
                blocking=False,
            )
        ]
    return []


_FACT_OUTCOMES: Final[dict[str, str]] = {
    "durable_evidence_rule": (
        "record exactly one `RALPH-FACT: durable_evidence_rule: <value>` line stating that "
        "committed files never cite a worktree-local or append-only record (a `tmp/` or "
        "`.agent/` file, a log, or an `*.ndjson` ledger) by line, row count, or excerpt, and "
        "that a profile's last run is a calendar date with a durable source (a CI run id, a "
        "committed baseline, or the gate-lane review entry); amend any rule in this file that "
        "asks for a last-run date or receipt so it requires that durable source, and replace "
        "existing volatile citations rather than re-pointing them"
    ),
}


def _fact_key(line: str) -> str | None:
    match = re.fullmatch(r"RALPH-FACT:\s*([^:]+):\s*\S.*", line)
    return str(match.group(1)).strip() if match else None


def _check_required_fact_keys(content: str, path: str, filename: str) -> list[PolicyFinding]:
    required = {
        key
        for line in starters.read_starter(filename).splitlines()
        if (key := _fact_key(line)) is not None
    }
    present_keys = [key for line in content.splitlines() if (key := _fact_key(line)) is not None]
    findings: list[PolicyFinding] = []
    for key in sorted(required):
        count = present_keys.count(key)
        if count == 1:
            continue
        findings.append(
            PolicyFinding(
                requirement_id=f"{markers.ID_PLACEHOLDER}:{filename}:fact-{key}",
                path=path,
                missing_evidence=(
                    f"required RALPH-FACT key {key!r} occurs {count} times; expected once"
                ),
                required_outcome=_FACT_OUTCOMES.get(
                    key, f"record exactly one verified `RALPH-FACT: {key}: <value>` line"
                ),
            )
        )
    return findings


def _check_capture_command_fact(content: str, path: str, filename: str) -> list[PolicyFinding]:
    if filename != Path(DESIGN_SYSTEM_POLICY_RELPATH).name:
        return []
    problem = capture_command_problem(content)
    if problem is None:
        return []
    return [
        PolicyFinding(
            requirement_id=f"{markers.ID_CMD_UNUSABLE}:{filename}:fact-design_capture_command",
            path=path,
            missing_evidence=f"the visual capture cannot use this policy's facts: {problem}",
            required_outcome=(
                "give each visual fact ONLY its bare value: `design_capture_command:` the bare "
                "capture command (e.g. `make visual-capture`), `design_target:` one URL, route or "
                "path without spaces (e.g. `http://localhost:3000/`), each viewport as WxH "
                "(e.g. `375x812`), themes and states as comma-separated names; move every "
                "explanation into the surrounding prose"
            ),
            blocking=problem != design_target_problem(content),
        )
    ]


def _check_template_banner(content: str, path: str, filename: str) -> list[PolicyFinding]:
    if markers.STARTER_TEMPLATE_TOKEN not in content:
        return []
    return [
        PolicyFinding(
            requirement_id=(f"{markers.ID_PLACEHOLDER}:{filename}:starter-template-banner"),
            path=path,
            missing_evidence=(
                f"file still contains the {markers.STARTER_TEMPLATE_TOKEN} starter template banner"
            ),
            required_outcome=(
                "rewrite the file into verified project policy and delete "
                "the starter template banner"
            ),
        )
    ]


def _check_markers(content: str, path: str, filename: str) -> list[PolicyFinding]:
    findings: list[PolicyFinding] = []
    lines = content.splitlines()
    first_line = next((line for line in lines if line.strip()), "")
    frozen_version = _frozen_schema_version(content)
    current_version = int(markers.SCHEMA_VERSION.removeprefix("v"))
    frozen_schema = (
        frozen_version is not None
        and frozen_version < current_version
        and markers.is_allowed_frozen_version(f"v{frozen_version}")
    )
    if first_line != markers.POLICY_SCHEMA_MARKER and not frozen_schema:
        missing_evidence = (
            f"unsupported freeze schema v{frozen_version}"
            if frozen_version is not None
            else f"missing schema marker {markers.POLICY_SCHEMA_MARKER}"
        )
        findings.append(
            PolicyFinding(
                requirement_id=f"{markers.ID_MARKER_MISSING}:schema-{filename}",
                path=path,
                missing_evidence=missing_evidence,
                required_outcome=(
                    f"upgrade this policy to {markers.SCHEMA_VERSION}: rewrite its rules into "
                    "the bundled starter's current structure and meaning, carrying the "
                    "project's own rules and facts across, then set the "
                    f"`{markers.POLICY_SCHEMA_MARKER}` marker; never change only the marker, "
                    "never freeze the file and never lower its schema (the user already chose "
                    "the upgrade; freezing is applied by Ralph Workflow itself)"
                ),
            )
        )
    expected_id = f"{markers.POLICY_ID_PREFIX} {filename} -->"
    if lines.count(expected_id) != 1:
        findings.append(
            PolicyFinding(
                requirement_id=f"{markers.ID_MARKER_MISSING}:id-{filename}",
                path=path,
                missing_evidence=f"missing policy-id line: {expected_id}",
                required_outcome=(
                    f"add the line `<!-- ralph-policy-id: {filename} -->` at the top of the file"
                ),
            )
        )
    return findings


def _frozen_schema_version(content: str) -> int | None:
    first_line = next((line for line in content.splitlines() if line.strip()), "")
    match = re.fullmatch(r"<!-- ralph-policy-schema: freeze v([0-9]+) -->", first_line)
    return int(match.group(1)) if match else None


def _check_required_headings(content: str, path: str, filename: str) -> list[PolicyFinding]:
    required = markers.REQUIRED_HEADINGS.get(filename, ())
    frozen_v = _frozen_schema_version(content)
    file_version = f"v{frozen_v}" if frozen_v is not None else markers.SCHEMA_VERSION
    spec = markers.spec_for_version(file_version)
    if spec.guard_inventory_header is None:
        required = tuple(h for h in required if h.lower() != "guard inventory")
    headings_present = _headings(content)
    return [
        PolicyFinding(
            requirement_id=f"{markers.ID_HEADING_MISSING}:{filename}:{required_heading}",
            path=path,
            missing_evidence=f"missing required heading '{required_heading}'",
            required_outcome=f"add a heading with the exact text '{required_heading}'",
        )
        for required_heading in required
        if required_heading.lower() not in headings_present
    ]


def _check_research_basis(content: str, path: str, filename: str) -> list[PolicyFinding]:
    findings: list[PolicyFinding] = []
    headings_lower = {h.lower() for h in _headings(content)}
    if "research basis" not in headings_lower:
        findings.append(
            PolicyFinding(
                requirement_id=f"{markers.ID_HEADING_MISSING}:{filename}:research-basis",
                path=path,
                missing_evidence="Research basis section is missing",
                required_outcome="add a 'Research basis' heading with at least one citation",
            )
        )
        return findings
    blocks = _citation_blocks(content)
    if not blocks:
        findings.append(
            PolicyFinding(
                requirement_id=f"{markers.ID_CITATION_MISSING}:{filename}:empty",
                path=path,
                missing_evidence=(
                    "Research basis section has no citations; "
                    f"each citation must include {', '.join(markers.CITATION_REQUIRED_FIELDS)}"
                ),
                required_outcome=(
                    "add at least one citation under Research basis with "
                    "publisher, title, URL (http), and review date"
                ),
            )
        )
        return findings
    findings.extend(_check_individual_citations(blocks, path, filename))
    return findings


_CITATION_PATH_VALUE_RE = re.compile(r"^[A-Za-z0-9_.][A-Za-z0-9_\-./]*$")


def _check_citation_path(
    fields: dict[str, str], index: int, *, path: str, filename: str
) -> list[PolicyFinding]:
    raw = fields.get("path")
    if not raw:
        return []
    if not _CITATION_PATH_VALUE_RE.match(raw):
        return [
            PolicyFinding(
                requirement_id=f"{markers.ID_CITATION_MISSING}:{filename}:block-{index}:path-malformed",
                path=path,
                missing_evidence=(
                    f"Research basis citation {index} declares an explicit `path:` value "
                    f"{raw!r} that is not a scheme-less relative path"
                ),
                required_outcome=(
                    f"replace the `path:` value in citation {index} with a scheme-less "
                    "relative path under the repository root, or remove the `path:` key"
                ),
            )
        ]
    workspace = _CITATION_PATH_WORKSPACE[0] if _CITATION_PATH_WORKSPACE else None
    if workspace is None:
        return []
    if workspace.exists(raw):
        return []
    return [
        PolicyFinding(
            requirement_id=f"{markers.ID_CITATION_MISSING}:{filename}:block-{index}:path-missing",
            path=path,
            missing_evidence=(
                f"Research basis citation {index} declares an explicit `path: {raw}` "
                "that does not resolve under the repository root"
            ),
            required_outcome=(
                f"create the cited file at `{raw}`, or remove the `path:` key from citation {index}"
            ),
        )
    ]


def _check_individual_citations(
    blocks: list[str],
    path: str,
    filename: str,
) -> list[PolicyFinding]:
    findings: list[PolicyFinding] = []
    for index, block in enumerate(blocks, start=1):
        lines = [line.strip().lstrip("*- ") for line in block.splitlines()]
        fields = {
            key: value.strip()
            for line in lines
            if ":" in line
            for key, value in [line.split(":", 1)]
        }
        missing = [field for field in markers.CITATION_REQUIRED_FIELDS if not fields.get(field)]
        url = fields.get("http", "")
        parsed = urlparse(url)
        valid_url = parsed.scheme == "https" and bool(parsed.netloc)
        valid_date = bool(
            re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", fields.get("review date", ""))
        )
        if not missing and valid_url and valid_date:
            findings.extend(_check_citation_path(fields, index, path=path, filename=filename))
            findings.extend(_check_citation_freshness(fields, index, path=path, filename=filename))
            continue
        findings.append(
            PolicyFinding(
                requirement_id=f"{markers.ID_CITATION_MISSING}:{filename}:block-{index}",
                path=path,
                missing_evidence=(
                    f"Research basis citation {index} has missing/invalid fields: "
                    f"missing={missing}, https_url={valid_url}, iso_date={valid_date}"
                ),
                required_outcome=(
                    f"add missing fields {missing} to citation {index} "
                    f"(publisher, title, http URL, review date)"
                ),
            )
        )
    return findings


def _check_placeholders(content: str, path: str, filename: str) -> list[PolicyFinding]:
    findings: list[PolicyFinding] = []
    placeholder = _contains_placeholder(content)
    if placeholder is not None:
        findings.append(
            PolicyFinding(
                requirement_id=f"{markers.ID_PLACEHOLDER}:{filename}",
                path=path,
                missing_evidence=f"unresolved placeholder token: {placeholder}",
                required_outcome=f"replace '{placeholder}' with verified project fact",
            )
        )
    fact_lines = _fact_lines(content)
    if not fact_lines:
        findings.append(
            PolicyFinding(
                requirement_id=f"{markers.ID_PLACEHOLDER}:{filename}:no-fact",
                path=path,
                missing_evidence=(
                    "policy file declares no resolved RALPH-FACT line; every "
                    "project-specific policy must enumerate its machine-"
                    "checkable project facts (test commands, paths, "
                    "owners, budgets, supported platforms, etc.) as "
                    "`RALPH-FACT: <key>: <value>` lines"
                ),
                required_outcome=(
                    "add at least one resolved `RALPH-FACT:` line naming a "
                    "verified project-specific fact; replace any starter "
                    "placeholder with a real value before removing this finding"
                ),
            )
        )
    for line in content.splitlines():
        if not line.startswith(markers.FACT_MARKER):
            continue
        for placeholder_token in markers.PLACEHOLDER_TOKENS:
            if placeholder_token in line:
                findings.append(
                    PolicyFinding(
                        requirement_id=f"{markers.ID_PLACEHOLDER}:{filename}:fact-line",
                        path=path,
                        missing_evidence=(
                            f"RALPH-FACT line contains placeholder '{placeholder_token}'"
                        ),
                        required_outcome="resolve every RALPH-FACT line with a verified value",
                    )
                )
                break
    return findings


def _check_commands(content: str, path: str, filename: str) -> list[PolicyFinding]:
    findings: list[PolicyFinding] = []
    command_values = _command_values(content)
    command_raw_values = _command_raw_lines(content)
    inapplicable_values = _inapplicable_lines(content)
    inapplicable_raw_values = _inapplicable_raw_lines(content)
    pending_raw_values = _pending_raw_lines(content)
    has_command = bool(command_values)
    has_inapplicable = bool(inapplicable_values)
    has_pending = bool(_pending_values(content))
    review_values = [
        line[len(markers.REVIEW_MARKER) :].strip()
        for line in content.splitlines()
        if _REVIEW_VALUE_RE.match(line)
    ]
    review_raw_values = [
        line[len(markers.REVIEW_MARKER) :].strip()
        for line in content.splitlines()
        if _REVIEW_LINE_RE.match(line)
    ]
    command_required = filename in _MANDATORY_GATE_FILES
    if (command_required and not has_command and not has_pending) or (
        not command_required
        and not has_command
        and not has_inapplicable
        and not review_values
        and not has_pending
    ):
        findings.append(
            PolicyFinding(
                requirement_id=f"{markers.ID_CMD_UNUSABLE}:{filename}:missing",
                path=path,
                missing_evidence=(
                    "file lacks a runnable RALPH-COMMAND gate or a RALPH-PENDING deferral"
                    if command_required
                    else "file contains no non-empty RALPH-COMMAND, RALPH-REVIEW, RALPH-INAPPLICABLE, or RALPH-PENDING line"
                ),
                required_outcome=(
                    "add at least one RALPH-COMMAND line with a real runnable "
                    "verification command (or RALPH-INAPPLICABLE with a "
                    "reason, or RALPH-PENDING for a gate not wired yet)"
                ),
            )
        )
    findings.extend(_check_individual_commands(command_raw_values, path, filename))
    findings.extend(_check_individual_inapplicables(inapplicable_raw_values, path, filename))
    findings.extend(_check_individual_pendings(pending_raw_values, path, filename))
    for index, value in enumerate(review_raw_values, start=1):
        lowered = value.lower()
        if not value or "evidence:" not in lowered or "owner:" not in lowered:
            findings.append(
                PolicyFinding(
                    requirement_id=f"{markers.ID_CMD_UNUSABLE}:{filename}:review-{index}",
                    path=path,
                    missing_evidence="RALPH-REVIEW lacks a procedure, evidence, or owner",
                    required_outcome=(
                        "declare `RALPH-REVIEW: <procedure>; evidence: <record>; owner: <role>`"
                    ),
                )
            )
    return findings


def _check_individual_inapplicables(
    inapplicable_values: list[str], path: str, filename: str
) -> list[PolicyFinding]:
    findings: list[PolicyFinding] = []
    for index, value in enumerate(inapplicable_values, start=1):
        if not value:
            findings.append(
                PolicyFinding(
                    requirement_id=(
                        f"{markers.ID_CMD_UNUSABLE}:{filename}:empty-inapplicable-{index}"
                    ),
                    path=path,
                    missing_evidence=(
                        f"RALPH-INAPPLICABLE line {index} is empty; the marker "
                        "must declare a reason or remove the line"
                    ),
                    required_outcome=(
                        "add the reason the gate does not apply "
                        "(e.g. 'no graphical surface in CI') or replace the "
                        "line with a real RALPH-COMMAND"
                    ),
                )
            )
            continue
        for placeholder_token in markers.PLACEHOLDER_TOKENS:
            if placeholder_token in value:
                findings.append(
                    PolicyFinding(
                        requirement_id=(
                            f"{markers.ID_CMD_UNUSABLE}:{filename}:placeholder-inapplicable-{index}"
                        ),
                        path=path,
                        missing_evidence=(
                            f"RALPH-INAPPLICABLE line {index} contains placeholder "
                            f"token '{placeholder_token}'"
                        ),
                        required_outcome=(
                            "replace the placeholder in RALPH-INAPPLICABLE with "
                            "the real reason the gate does not apply"
                        ),
                    )
                )
                break
        lowered = value.lower()
        if filename == "testing-policy.md":
            findings.append(
                PolicyFinding(
                    requirement_id=f"{markers.ID_CMD_UNUSABLE}:{filename}:mandatory-{index}",
                    path=path,
                    missing_evidence="automated testing is mandatory for behavior-bearing software",
                    required_outcome="replace RALPH-INAPPLICABLE with a real testing gate",
                )
            )
        elif filename == "typechecking-policy.md" and not (
            lowered.startswith("exceptional case: no suitable maintained checker exists;")
            or lowered.startswith(
                "exceptional case: technically non-checkable first-party surface;"
            )
        ):
            findings.append(
                PolicyFinding(
                    requirement_id=f"{markers.ID_CMD_UNUSABLE}:{filename}:unsupported-reason-{index}",
                    path=path,
                    missing_evidence="type-checking exception is not an enumerated exceptional case",
                    required_outcome=(
                        "use a maintained checker or an exact exceptional-case declaration"
                    ),
                )
            )
        elif filename == "typechecking-policy.md" and not all(
            field in lowered
            for field in (
                "evidence:",
                "owner:",
                "expiry:",
                "warning:",
                "review trigger:",
            )
        ):
            findings.append(
                PolicyFinding(
                    requirement_id=f"{markers.ID_CMD_UNUSABLE}:{filename}:incomplete-exception-{index}",
                    path=path,
                    missing_evidence=(
                        "type-checking exception lacks evidence, owner, expiry, warning, or review trigger"
                    ),
                    required_outcome=(
                        "record every required exception field and keep the warning visible"
                    ),
                )
            )
        elif filename == "linting-policy.md" and not (
            lowered.startswith("exceptional case: no suitable maintained linter exists;")
            or lowered.startswith("exceptional case: technically non-lintable first-party surface;")
        ):
            findings.append(
                PolicyFinding(
                    requirement_id=f"{markers.ID_CMD_UNUSABLE}:{filename}:unsupported-reason-{index}",
                    path=path,
                    missing_evidence=(
                        "inapplicability lacks technical non-support evidence and a review trigger"
                    ),
                    required_outcome=(
                        "use a maintained gate, or state that no suitable maintained tool exists "
                        "or checking is technically inapplicable, with a review trigger"
                    ),
                )
            )
        elif filename == "linting-policy.md" and not all(
            field in lowered
            for field in (
                "evidence:",
                "owner:",
                "expiry:",
                "warning:",
                "review trigger:",
            )
        ):
            findings.append(
                PolicyFinding(
                    requirement_id=f"{markers.ID_CMD_UNUSABLE}:{filename}:incomplete-exception-{index}",
                    path=path,
                    missing_evidence=(
                        "lint/format exception lacks evidence, owner, expiry, warning, or review trigger"
                    ),
                    required_outcome=(
                        "record every required exception field and keep the warning visible"
                    ),
                )
            )
    return findings


def _check_individual_commands(
    command_values: list[str], path: str, filename: str
) -> list[PolicyFinding]:
    findings: list[PolicyFinding] = []
    for index, value in enumerate(command_values, start=1):
        if not value:
            findings.append(
                PolicyFinding(
                    requirement_id=f"{markers.ID_CMD_UNUSABLE}:{filename}:empty-cmd-{index}",
                    path=path,
                    missing_evidence=f"RALPH-COMMAND line {index} is empty",
                    required_outcome="remove the empty command or replace it with a runnable command",
                )
            )
            continue
        for placeholder_token in markers.PLACEHOLDER_TOKENS:
            if placeholder_token in value:
                findings.append(
                    PolicyFinding(
                        requirement_id=(
                            f"{markers.ID_CMD_UNUSABLE}:{filename}:placeholder-cmd-{index}"
                        ),
                        path=path,
                        missing_evidence=(
                            f"RALPH-COMMAND line {index} contains placeholder "
                            f"token '{placeholder_token}'"
                        ),
                        required_outcome=(
                            "replace the placeholder in RALPH-COMMAND with the "
                            "real runnable command"
                        ),
                    )
                )
                break
        else:
            if not _command_is_approved(value):
                first_token = _command_first_token(value)
                findings.append(
                    PolicyFinding(
                        requirement_id=(
                            f"{markers.ID_CMD_UNUSABLE}:{filename}:unapproved-cmd-{index}"
                        ),
                        path=path,
                        missing_evidence=(
                            f"RALPH-COMMAND line {index} starts with "
                            f"'{first_token}', which is not in the "
                            "approved gate-tools allowlist; declared "
                            "gates MUST be executable verification "
                            "commands (analysis feedback regression)"
                        ),
                        required_outcome=(
                            "replace the command with one whose first "
                            "token is on the approved gate-tools "
                            "allowlist (e.g. `make <target>`, `pytest`, "
                            "`mypy`, `ruff`, `cargo`, `go`, `npm`, `pnpm`, "
                            "`yarn`, `uv run`, ...) or declare the gate "
                            "inapplicable via a `RALPH-INAPPLICABLE:` line"
                        ),
                    )
                )
    return findings


def _check_per_language_coverage(workspace: Workspace, stack: ProjectStack) -> list[PolicyFinding]:
    required_langs = evidence.required_languages(stack)
    if not required_langs:
        return []
    findings: list[PolicyFinding] = []
    for filename in ("typechecking-policy.md", "linting-policy.md"):
        path = f"{markers.CANONICAL_DIR}{filename}"
        if not workspace.exists(path):
            continue
        content = workspace.read(path)
        blocks = _lang_blocks(content)
        empty_lang_inapplicable = _find_empty_per_language_inapplicable(content)
        for language in sorted(required_langs):
            if language not in blocks:
                findings.append(
                    PolicyFinding(
                        requirement_id=f"{markers.ID_LANG_COVERAGE}:{filename}:{language}",
                        path=path,
                        missing_evidence=(f"no RALPH-LANG block for '{language}' in {filename}"),
                        required_outcome=(
                            f"add `RALPH-LANG: {language}` followed by a "
                            "RALPH-COMMAND, RALPH-INAPPLICABLE, or "
                            "RALPH-PENDING line for this language"
                        ),
                    )
                )
                continue
            has_command, has_inapplicable, has_pending = blocks[language]
            if not has_command and not has_inapplicable and not has_pending:
                findings.append(
                    PolicyFinding(
                        requirement_id=f"{markers.ID_LANG_COVERAGE}:{filename}:{language}:empty",
                        path=path,
                        missing_evidence=(
                            f"RALPH-LANG block for '{language}' has no "
                            "non-empty RALPH-COMMAND, RALPH-INAPPLICABLE, or "
                            "RALPH-PENDING"
                        ),
                        required_outcome=(
                            f"add a non-empty RALPH-COMMAND, "
                            f"RALPH-INAPPLICABLE, or RALPH-PENDING line after "
                            f"`RALPH-LANG: {language}`"
                        ),
                    )
                )
            if language in empty_lang_inapplicable:
                findings.append(
                    PolicyFinding(
                        requirement_id=(
                            f"{markers.ID_LANG_COVERAGE}:{filename}:{language}:empty-inapplicable"
                        ),
                        path=path,
                        missing_evidence=(
                            f"RALPH-LANG block for '{language}' contains an "
                            "empty RALPH-INAPPLICABLE line; the marker must "
                            "declare a reason or be replaced by RALPH-COMMAND"
                        ),
                        required_outcome=(
                            f"add a real reason after `RALPH-INAPPLICABLE:` in "
                            f"the `{language}` block, or remove the empty "
                            "marker and add a runnable RALPH-COMMAND instead"
                        ),
                    )
                )
    return findings


def _find_empty_per_language_inapplicable(content: str) -> set[str]:
    out: set[str] = set()
    current_lang: str | None = None
    for line in content.splitlines():
        lang_match = _LANG_LINE_RE.match(line)
        if lang_match is not None:
            current_lang = str(lang_match.group(1)).strip()
            continue
        if current_lang is None:
            continue
        stripped = (
            line[len(markers.INAPPLICABLE_MARKER) :].strip()
            if line.startswith(markers.INAPPLICABLE_MARKER)
            else None
        )
        if line.startswith(markers.INAPPLICABLE_MARKER) and not stripped:
            out.add(current_lang)
    return out


_MIN_TABLE_LINES: Final[int] = 2


def _validate_deterministic_enforcer(
    path: str,
    row_lang_cell: str,
    enforcer_id: str,
    known_enforcers: frozenset[str] | None,
) -> PolicyFinding | None:
    if not enforcer_id:
        return PolicyFinding(
            requirement_id=markers.BANNED_CONSTRUCT_UNCOVERED_FINDING_ID,
            path=path,
            missing_evidence=f"ban table row '{row_lang_cell}' has empty deterministic enforcer ID",
            required_outcome=(
                f"provide a resolvable enforcer ID after 'deterministic:' for '{row_lang_cell}'"
            ),
        )
    if known_enforcers is not None and enforcer_id not in known_enforcers:
        return PolicyFinding(
            requirement_id=markers.BANNED_CONSTRUCT_UNCOVERED_FINDING_ID,
            path=path,
            missing_evidence=(
                f"ban table row '{row_lang_cell}' references unknown enforcer ID {enforcer_id!r}"
            ),
            required_outcome=(
                f"ensure {enforcer_id!r} matches a declared RALPH-COMMAND value or verify.py step label"
            ),
        )
    return None


def _validate_ban_enforcer(
    path: str,
    row_lang_cell: str,
    enforcement_val: str | None,
    enforcer_col: int | None,
    known_enforcers: frozenset[str] | None,
) -> PolicyFinding | None:
    if enforcement_val is None or enforcement_val.startswith("advisory:"):
        return None
    if enforcement_val.startswith("deterministic:"):
        return _validate_deterministic_enforcer(
            path,
            row_lang_cell,
            enforcement_val[len("deterministic:") :].strip(),
            known_enforcers,
        )
    if enforcer_col is not None:
        return _validate_deterministic_enforcer(
            path,
            row_lang_cell,
            enforcement_val.strip(),
            known_enforcers,
        )
    return None


def _extract_ban_table_lines(content: str, heading: str) -> list[str] | None:
    if heading not in content:
        return None
    section_text = content.split(heading, 1)[1]
    next_heading_idx = section_text.find("\n## ")
    if next_heading_idx != -1:
        section_text = section_text[:next_heading_idx]
    return [
        line.strip()
        for line in section_text.splitlines()
        if line.strip().startswith("|") and line.strip().endswith("|")
    ]


def _row_enforcement(cells: list[str], enforcer_col: int | None) -> str | None:
    if enforcer_col is not None and len(cells) > enforcer_col:
        return cells[enforcer_col]
    for cell in cells:
        if cell.startswith("deterministic:") or cell.startswith("advisory:"):
            return cell
    return None


def _check_ban_table_coverage(
    workspace: Workspace,
    stack: ProjectStack,
    *,
    known_enforcers: frozenset[str] | None = None,
) -> list[PolicyFinding]:
    required_langs = evidence.required_languages(stack)
    if not required_langs:
        return []

    path = f"{markers.CANONICAL_DIR}clean-code-policy.md"
    if not workspace.exists(path):
        return []

    heading = "## Verifiable constructs and banned escape hatches"
    table_lines = _extract_ban_table_lines(workspace.read(path), heading)
    if table_lines is None:
        return [
            PolicyFinding(
                requirement_id=markers.BANNED_CONSTRUCT_UNCOVERED_FINDING_ID,
                path=path,
                missing_evidence=f"ban table under '{heading}' is missing for required language '{lang}'",
                required_outcome=(
                    f"add '{heading}' with a ban table containing a row for '{lang}'"
                ),
            )
            for lang in sorted(required_langs)
        ]

    if len(table_lines) < _MIN_TABLE_LINES:
        return [
            PolicyFinding(
                requirement_id=markers.BANNED_CONSTRUCT_UNCOVERED_FINDING_ID,
                path=path,
                missing_evidence=f"ban table under '{heading}' has no table rows for required language '{lang}'",
                required_outcome=(
                    f"add a markdown table with a row for '{lang}' under '{heading}'"
                ),
            )
            for lang in sorted(required_langs)
        ]

    header_cells = [c.strip().lower() for c in table_lines[0].split("|")[1:-1]]
    lang_col = 0
    enforcer_col: int | None = None
    for idx, col in enumerate(header_cells):
        if "language" in col:
            lang_col = idx
        elif col in ("enforcement", "enforcer"):
            enforcer_col = idx

    covered_langs: set[str] = set()
    findings: list[PolicyFinding] = []

    for row_line in table_lines[2:]:
        cells = [c.strip() for c in row_line.split("|")[1:-1]]
        if not cells or len(cells) <= lang_col:
            continue
        row_lang_cell = cells[lang_col]
        enforcement_val = _row_enforcement(cells, enforcer_col)

        parts: list[str] = [
            p.strip() for p in row_lang_cell.replace("/", ",").split(",") if p.strip()
        ]
        for part in parts:
            covered_langs.add(part.lower())
        covered_langs.add(row_lang_cell.strip().lower())

        finding = _validate_ban_enforcer(
            path,
            row_lang_cell,
            enforcement_val,
            enforcer_col,
            known_enforcers,
        )
        if finding is not None:
            findings.append(finding)

    findings.extend(
        PolicyFinding(
            requirement_id=markers.BANNED_CONSTRUCT_UNCOVERED_FINDING_ID,
            path=path,
            missing_evidence=(
                f"ban table under '{heading}' lacks a row for required language '{lang}'"
            ),
            required_outcome=(
                f"add a row for '{lang}' to the ban table with banned constructs and a valid enforcer ID"
            ),
        )
        for lang in sorted(required_langs)
        if lang.lower() not in covered_langs
    )

    return findings


__all__ = [
    "_check_ban_table_coverage",
    "_check_commands",
    "_check_guard_inventory",
    "_check_markers",
    "_check_per_language_coverage",
    "_check_placeholders",
    "_check_required_fact_keys",
    "_check_required_headings",
    "_check_research_basis",
    "_check_template_banner",
    "_frozen_schema_version",
    "_parse_guard_inventory",
]
