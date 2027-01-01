from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from ralph.project_policy._required_headings import REQUIRED_HEADINGS

SCHEMA_VERSION: Final[str] = "v7"
POLICY_SCHEMA_MARKER: Final[str] = "<!-- ralph-policy-schema: v7 -->"
FREEZE_MARKER_RE: Final[re.Pattern[str]] = re.compile(
    r"<!-- ralph-policy-schema: freeze v([0-9]+) -->"
)
POLICY_CONTRACT_VERSION: Final[str] = "2026-11-27.2"

OPT_OUT_MARKER: Final[str] = "<!-- ralph-workflow-policy: skip -->"

SIGNIFICANT_HEADING_PREFIX: Final[str] = "#"
SIGNIFICANT_NONEMPTY_LINE_THRESHOLD: Final[int] = 10

AGENTS_BLOCK_BEGIN_V1: Final[str] = "<!-- ralph-workflow-policy:begin v1 -->"
AGENTS_BLOCK_BEGIN: Final[str] = "<!-- ralph-workflow-policy:begin v3 -->"
AGENTS_BLOCK_END: Final[str] = "<!-- ralph-workflow-policy:end -->"

AGENTS_BLOCK_BEGIN_RE: Final[re.Pattern[str]] = re.compile(
    r"<!-- ralph-workflow-policy:begin v\d+ -->"
)

CANONICAL_DIR: Final[str] = "docs/ralph-workflow-policy/"
APPLICABILITY_OVERRIDES_PATH: Final[str] = "docs/ralph-workflow-policy/applicability.toml"
PORTFOLIO_PATH: Final[str] = "docs/ralph-workflow-policy/policy-portfolio.toml"
PORTFOLIO_SCHEMA_VERSION: Final[str] = "v3"

AGENTS_MD: Final[str] = "AGENTS.md"
CLAUDE_MD: Final[str] = "CLAUDE.md"

CORE_POLICY_FILES: Final[tuple[str, ...]] = (
    "execution-kernel.md",
    "testing-policy.md",
    "typechecking-policy.md",
    "linting-policy.md",
    "dependency-policy.md",
    "verification-policy.md",
    "gate-script-policy.md",
    "agent-policy.md",
    "clean-code-policy.md",
    "documentation-policy.md",
    "security-policy.md",
    "architecture-policy.md",
)


_V4_CORE_FILES: Final[tuple[str, ...]] = (
    "testing-policy.md",
    "typechecking-policy.md",
    "linting-policy.md",
    "dependency-policy.md",
    "verification-policy.md",
    "gate-script-policy.md",
    "agent-policy.md",
    "clean-code-policy.md",
    "documentation-policy.md",
    "security-policy.md",
    "architecture-policy.md",
)

CONDITIONAL_POLICY_FILES: Final[dict[str, str]] = {
    "design-system": "design-system-policy.md",
    "ux": "ux-policy.md",
    "performance": "performance-policy.md",
    "memory-usage": "memory-usage-policy.md",
    "accessibility": "accessibility-policy.md",
    "api-compatibility": "api-compatibility-policy.md",
    "data-storage": "data-storage-policy.md",
    "reliability-observability": "reliability-observability-policy.md",
    "privacy": "privacy-policy.md",
    "release-deployment": "release-deployment-policy.md",
}

CONDITIONAL_SIGNAL_PATHS: Final[dict[str, tuple[str, ...]]] = {
    "api-compatibility": (
        "openapi.json",
        "openapi.yaml",
        "openapi.yml",
        "docs/api.md",
        "docs/public-api.md",
    ),
    "data-storage": (
        "migrations/",
        "db/migrate/",
        "db/migrations/",
        "alembic/",
        "prisma/schema.prisma",
    ),
    "reliability-observability": (
        "k8s/",
        "deploy/",
        "docs/operations.md",
    ),
    "privacy": (
        "PRIVACY.md",
        "docs/privacy.md",
        "docs/data-classification.md",
    ),
    "release-deployment": (
        ".github/workflows/release.yml",
        ".github/workflows/release.yaml",
        "RELEASING.md",
        "docs/releasing.md",
    ),
}

POLICY_ID_PREFIX: Final[str] = "<!-- ralph-policy-id:"

FACT_MARKER: Final[str] = "RALPH-FACT:"
COMMAND_MARKER: Final[str] = "RALPH-COMMAND:"
INAPPLICABLE_MARKER: Final[str] = "RALPH-INAPPLICABLE:"
REVIEW_MARKER: Final[str] = "RALPH-REVIEW:"
LANG_MARKER: Final[str] = "RALPH-LANG:"
PENDING_MARKER: Final[str] = "RALPH-PENDING:"
PENDING_SENTINEL: Final[str] = "RALPH-PENDING"

PLACEHOLDER_TOKENS: Final[tuple[str, ...]] = (
    "TODO",
    "TBD",
    "FIXME",
    "<REPLACE>",
    "{{",
    "REPLACE-ME",
    "PROJECT-FACT-UNRESOLVED",
    "<date>",
    "<trigger>",
)

STARTER_TEMPLATE_TOKEN: Final[str] = "RALPH-STARTER-TEMPLATE"

APPROVED_GATE_TOOLS: Final[frozenset[str]] = frozenset(
    {
        "make",
        "pytest",
        "mypy",
        "ruff",
        "cargo",
        "go",
        "npm",
        "pnpm",
        "yarn",
        "npx",
        "uv",
        "python",
        "python3",
        "node",
        "tsc",
        "ts-node",
        "eslint",
        "prettier",
        "black",
        "isort",
        "flake8",
        "pylint",
        "bandit",
        "safety",
        "semgrep",
        "gitleaks",
        "detect-secrets",
        "gosec",
        "golangci-lint",
        "shellcheck",
        "hadolint",
        "docker",
        "docker-compose",
        "kubectl",
        "terraform",
        "ansible",
        "bundle",
        "bun",
        "composer",
        "dotnet",
        "gradle",
        "mvn",
        "php",
        "swift",
        "mix",
    }
)

CITATION_REQUIRED_FIELDS: Final[tuple[str, ...]] = (
    "publisher",
    "title",
    "http",
    "review date",
)

UI_FRAMEWORK_SIGNALS: Final[frozenset[str]] = frozenset(
    {
        "React",
        "Vue",
        "Angular",
        "Svelte",
        "Next.js",
        "Nuxt",
        "Gatsby",
        "Tauri",
        "Leptos",
        "Yew",
    }
)

CSS_LANGUAGE_SIGNALS: Final[frozenset[str]] = frozenset({"CSS", "SCSS", "Sass", "Less"})

UX_APP_FRAMEWORKS: Final[frozenset[str]] = frozenset(
    {"React", "Vue", "Angular", "Svelte", "Next.js", "Nuxt", "Gatsby"}
)

UX_ROUTER_DEP_SIGNALS: Final[tuple[str, ...]] = (
    "react-router",
    "@angular/router",
    "vue-router",
    "@remix-run",
    "react-navigation",
    "@tanstack/router",
)

PERF_SIGNAL_PATHS: Final[tuple[str, ...]] = (
    "performance-budget.json",
    "lighthouse-budget.json",
    ".lighthouserc.js",
    ".lighthouserc.json",
    "benches/",
    "criterion.toml",
)

PERF_DEP_SIGNALS: Final[tuple[str, ...]] = (
    "k6",
    "artillery",
    "lighthouse",
)

MEMORY_SIGNAL_PATHS: Final[tuple[str, ...]] = (
    "docs/memory-budget.md",
    "memory-budget.json",
    ".soak-test.json",
    "soak-tests/",
)

MEMORY_DEP_SIGNALS: Final[tuple[str, ...]] = (
    "memlab",
    "clinic",
    "heaptrack",
)

MIGRATION_CANDIDATE_PATHS: Final[tuple[str, ...]] = (
    "AGENTS.md",
    "CONTRIBUTING.md",
    "CONTRIBUTING.rst",
    "TESTING.md",
    "DEVELOPMENT.md",
    "SECURITY.md",
    ".github/SECURITY.md",
    "docs/testing.md",
    "docs/development.md",
    "docs/contributing.md",
    "docs/security.md",
    ".github/CONTRIBUTING.md",
)

MIGRATION_DOCS_GLOB_DIR: Final[str] = "docs"

MIGRATION_HEADING_RECOGNIZERS: Final[tuple[str, ...]] = (
    "test policy",
    "testing policy",
    "linting policy",
    "type checking policy",
    "dependency policy",
    "verification policy",
    "agent policy",
    "clean code policy",
    "documentation policy",
    "security policy",
    "threat model",
)

MIGRATED_MARKER_TEMPLATE: Final[str] = (
    "<!-- ralph-workflow-policy:migrated -> docs/ralph-workflow-policy/{target} -->"
)

MIGRATED_MARKER_PREFIX: Final[str] = "<!-- ralph-workflow-policy:migrated ->"

CACHE_REL_PATH: Final[str] = ".agent/tmp/policy_readiness_cache.json"
CAPTURE_FAILURE_REL_PATH: Final[str] = ".agent/visual_capture_failure.json"
CAPTURED_PICTURES_REL_PATH: Final[str] = ".agent/visual_capture_pictures.json"
SCHEMA_CHOICE_REL_PATH: Final[str] = ".agent/policy_schema_choice.json"
POLICY_REMEDIATION_WRITES_REL_PATH: Final[str] = ".agent/policy_remediation_writes.json"
POLICY_OPEN_POINTS_REL_PATH: Final[str] = ".agent/policy_open_points.json"

ID_CORE_MISSING: Final[str] = "RWP-CORE"
ID_CMD_UNUSABLE: Final[str] = "RWP-CMD"
ID_LANG_COVERAGE: Final[str] = "RWP-LANG"
ID_CITATION_MISSING: Final[str] = "RWP-CITATION"
ID_HEADING_MISSING: Final[str] = "RWP-HEADING"
ID_PLACEHOLDER: Final[str] = "RWP-PLACEHOLDER"
ID_MARKER_MISSING: Final[str] = "RWP-MARKER"
ID_PENDING: Final[str] = "RWP-PENDING"
ID_AGENTS_MD_MISSING: Final[str] = "RWP-AGENTS-MD"
ID_CLAUDE_MD_MISSING: Final[str] = "RWP-CLAUDE-MD"
ID_DOMAIN: Final[str] = "RWP-DOMAIN"
ID_MIGRATE: Final[str] = "RWP-MIGRATE-UNRECONCILED"
ID_PORTFOLIO: Final[str] = "RWP-PORTFOLIO"
ID_INVENTORY: Final[str] = "RWP-INVENTORY"
ID_TIME_BUDGET: Final[str] = "RWP-TIME-BUDGET"
ID_VOLATILE_EVIDENCE: Final[str] = "RWP-VOLATILE-EVIDENCE"
ID_SCHEMA_CONTENT: Final[str] = "RWP-SCHEMA-CONTENT"
ID_PROTECTED_RULE: Final[str] = "RWP-PROTECTED-RULE"

_BYPASS_RULES: Final[tuple[str, ...]] = (
    "a lint or type-check rule is disabled, narrowed, or suppressed only for one of three "
    "reasons: the code is owned by another party and the project cannot change it, the code "
    "is generated, or the code is the narrow boundary that calls a foreign api with no type "
    "information (ffi).",
    "every other disable, suppression, threshold increase, or strictness reduction is "
    "forbidden, whatever reason accompanies it.",
    "rule strength only increases.",
    "an agent never disables, downgrades, deletes, or narrows a lint or type-check rule, "
    "raises a threshold, or adds an exclusion so that a check passes;",
)

PROTECTED_RULES: Final[dict[str, tuple[str, ...]]] = {
    "clean-code-policy.md": (
        "source code contains no comments.",
        "editing code means deleting any comment found in the touched region.",
        "docstrings are banned the same way as comments",
        "there is no inline bypass marker and no baseline.",
        "no first-party source file exceeds 500 lines, no function or method exceeds 50 lines, "
        "and no function exceeds a cyclomatic complexity of 10.",
        "tests are first-party source.",
        "the project's linter enforces each limit",
        "these limits are maximums: a project may lower them, never raise them.",
    ),
    "documentation-policy.md": ("docstrings are banned.",),
    "verification-policy.md": (
        "time limits are judged on contention-adjusted time:",
        "is inconclusive, not a defect:",
        "only an overrun on an uncontended run is a defect to optimize.",
        "never start a second full gate while one is running for the same worktree.",
        "no process, temporary directory, browser profile, container, or file watch survives "
        "a gate run, and the gate fails when one does:",
    ),
    "linting-policy.md": (
        "inline suppressions are forbidden.",
        "the lint configuration starts by enabling every rule.",
        *_BYPASS_RULES,
    ),
    "typechecking-policy.md": (
        "inline suppressions are forbidden.",
        "an existing suppression outside the three permitted reasons below is removed by "
        "fixing the code it covers.",
        *_BYPASS_RULES,
    ),
}
RETIRED_SCHEMA_WORDING: Final[dict[str, dict[str, tuple[str, ...]]]] = {
    "v7": {
        "verification-policy.md": (
            "fail on exceed",
            "with no headroom, as the enforced budget",
            "so the gate fails the moment the project gets slower",
            "the fast path must fail when it exceeds that budget",
        ),
        "testing-policy.md": ("with no headroom, as `suite_time_budget`",),
    },
}
RETIRED_SCHEMA_RULE: Final[dict[str, str]] = {
    "v7": (
        "under v7 a time-budgeted gate fails only past the cap, never because a run came in "
        "slower than the recorded measurement; the measurement is what re-measurement is "
        "compared against, and a contended overrun gets exactly one re-run"
    ),
}

CLAIM_SCOPE_MISSING_FINDING_ID: Final[str] = "RWP-INVENTORY:CLAIM-SCOPE-MISSING"
CLAIM_SCOPE_MULTI_SENTENCE_FINDING_ID: Final[str] = "RWP-INVENTORY:CLAIM-SCOPE-MULTI-SENTENCE"
RATCHET_UNCOVERED_FINDING_ID: Final[str] = "RWP-INVENTORY:RATCHET-UNCOVERED"
CONTROL_ORPHAN_FINDING_ID: Final[str] = "RWP-INVENTORY:CONTROL-ORPHAN"

ENFORCEMENT_MISSING_FINDING_ID: Final[str] = "RWP-INVENTORY:ENFORCEMENT-MISSING"
ENFORCEMENT_UNKNOWN_ID_FINDING_ID: Final[str] = "RWP-INVENTORY:ENFORCEMENT-UNKNOWN-ID"
ENFORCEMENT_ADVISORY_NO_TRIGGER_FINDING_ID: Final[str] = (
    "RWP-INVENTORY:ENFORCEMENT-ADVISORY-NO-TRIGGER"
)
BANNED_CONSTRUCT_UNCOVERED_FINDING_ID: Final[str] = "RWP-LINT:BANNED-CONSTRUCT-UNCOVERED"

ID_INSTRUCTION: Final[str] = "RWP-INSTRUCTION"
MANAGED_BLOCK_LINE_BUDGET_FINDING_ID: Final[str] = "RWP-AGENTS-MD:MANAGED-BLOCK-LINE-BUDGET"
PROJECT_AGENTS_MD_LINE_BUDGET_FINDING_ID: Final[str] = "RWP-AGENTS-MD:PROJECT-LINE-BUDGET"
AGENTS_MD_CITED_PATH_FINDING_ID: Final[str] = "RWP-AGENTS-MD:CITED-PATH-MISSING"
HIDDEN_UNICODE_FINDING_ID: Final[str] = "RWP-INSTRUCTION:HIDDEN-UNICODE"
RESEARCH_FRESHNESS_FINDING_ID: Final[str] = "RWP-CITATION:RESEARCH-FRESHNESS"

MANAGED_BLOCK_LINE_BUDGET: Final[int] = 40
PROJECT_AGENTS_MD_LINE_BUDGET: Final[int] = 200
RESEARCH_FRESHNESS_MAX_DAYS: Final[int] = 365

GUARD_INVENTORY_HEADING: Final[str] = "## Guard inventory"
_V5_GUARD_INVENTORY_HEADER: Final[tuple[str, ...]] = (
    "Guard",
    "Owner",
    "Protected outcome",
    "Detected condition",
    "Claim scope",
    "Retirement trigger",
)
GUARD_INVENTORY_HEADER: Final[tuple[str, ...]] = (
    "Guard",
    "Owner",
    "Protected outcome",
    "Detected condition",
    "Claim scope",
    "Enforcement",
    "Retirement trigger",
)

_GUARD_INVENTORY_CLAIM_SCOPE_MAX_SENTENCES: Final[int] = 1


@dataclass(frozen=True, slots=True)
class PolicyVersionSpec:
    version: str
    core_manifest: tuple[str, ...]
    guard_inventory_header: tuple[str, ...] | None
    portfolio_schema_version: tuple[str, ...]
    allowed_frozen: bool = True
    requires_ban_table_coverage: bool = True

    @property
    def guard_inventory_columns(self) -> int:
        return len(self.guard_inventory_header) if self.guard_inventory_header is not None else 0


VERSION_SPECS: Final[dict[str, PolicyVersionSpec]] = {
    "v4": PolicyVersionSpec(
        version="v4",
        core_manifest=_V4_CORE_FILES,
        guard_inventory_header=None,
        portfolio_schema_version=("v1", "v2"),
        allowed_frozen=True,
        requires_ban_table_coverage=False,
    ),
    "v5": PolicyVersionSpec(
        version="v5",
        core_manifest=CORE_POLICY_FILES,
        guard_inventory_header=_V5_GUARD_INVENTORY_HEADER,
        portfolio_schema_version=("v2",),
        allowed_frozen=True,
        requires_ban_table_coverage=False,
    ),
    "v6": PolicyVersionSpec(
        version="v6",
        core_manifest=CORE_POLICY_FILES,
        guard_inventory_header=GUARD_INVENTORY_HEADER,
        portfolio_schema_version=("v3",),
        allowed_frozen=True,
        requires_ban_table_coverage=True,
    ),
    "v7": PolicyVersionSpec(
        version="v7",
        core_manifest=CORE_POLICY_FILES,
        guard_inventory_header=GUARD_INVENTORY_HEADER,
        portfolio_schema_version=("v3",),
        allowed_frozen=True,
        requires_ban_table_coverage=True,
    ),
}


def core_files_for_version(v: str | None) -> tuple[str, ...]:
    if v is not None and v in VERSION_SPECS:
        return VERSION_SPECS[v].core_manifest
    return CORE_POLICY_FILES


def spec_for_version(v: str | None) -> PolicyVersionSpec:
    if v is not None and v in VERSION_SPECS:
        return VERSION_SPECS[v]
    return VERSION_SPECS[SCHEMA_VERSION]


def is_allowed_frozen_version(v: str) -> bool:
    spec = VERSION_SPECS.get(v)
    return spec is not None and spec.allowed_frozen


def frozen_policy_version(content: str) -> int | None:
    first_line = next((line for line in content.splitlines() if line.strip()), "")
    match = FREEZE_MARKER_RE.fullmatch(first_line.strip())
    return int(match.group(1)) if match else None


def guard_inventory_header_for_version(v: str | None) -> tuple[str, ...] | None:
    if v is not None and v in VERSION_SPECS:
        return VERSION_SPECS[v].guard_inventory_header
    return VERSION_SPECS[SCHEMA_VERSION].guard_inventory_header


def default_portfolio_schema_version_for_version(v: str | None) -> str:
    if v is not None and v in VERSION_SPECS:
        return VERSION_SPECS[v].portfolio_schema_version[0]
    return VERSION_SPECS[SCHEMA_VERSION].portfolio_schema_version[0]


def _schema_version_number(version: str) -> int:
    return int(version[1:])


def portfolio_schema_version_ladder() -> tuple[str, ...]:
    versions = {ver for spec in VERSION_SPECS.values() for ver in spec.portfolio_schema_version}
    return tuple(sorted(versions, key=_schema_version_number))


def supported_portfolio_schema_versions() -> frozenset[str]:
    return frozenset(
        ver for spec in VERSION_SPECS.values() for ver in spec.portfolio_schema_version
    )


RATCHET_DECLARATION_PHRASES: Final[tuple[str, ...]] = (
    "ratcheted",
    "ratchet",
    "MUST NOT grow",
    "MUST NOT increase",
)

CONTROL_TOKEN_RE: Final[str] = r"<!--\s*ralph-control:\s*([a-z0-9-]+)\s*-->"
CONTROL_ID_RE: Final[str] = r"`([a-z0-9-]+)`"


CLAIM_SCOPE_PHRASES: Final[tuple[str, ...]] = (
    "enforced",
    "guaranteed",
    "ensures",
    "always",
    "prevents all",
    "all ",
)


__all__ = [
    "AGENTS_BLOCK_BEGIN",
    "AGENTS_BLOCK_BEGIN_RE",
    "AGENTS_BLOCK_BEGIN_V1",
    "AGENTS_BLOCK_END",
    "AGENTS_MD",
    "AGENTS_MD_CITED_PATH_FINDING_ID",
    "APPLICABILITY_OVERRIDES_PATH",
    "APPROVED_GATE_TOOLS",
    "BANNED_CONSTRUCT_UNCOVERED_FINDING_ID",
    "CACHE_REL_PATH",
    "CANONICAL_DIR",
    "CITATION_REQUIRED_FIELDS",
    "CLAIM_SCOPE_MISSING_FINDING_ID",
    "CLAIM_SCOPE_MULTI_SENTENCE_FINDING_ID",
    "CLAIM_SCOPE_PHRASES",
    "CLAUDE_MD",
    "COMMAND_MARKER",
    "CONDITIONAL_POLICY_FILES",
    "CONDITIONAL_SIGNAL_PATHS",
    "CONTROL_ID_RE",
    "CONTROL_ORPHAN_FINDING_ID",
    "CONTROL_TOKEN_RE",
    "CORE_POLICY_FILES",
    "CSS_LANGUAGE_SIGNALS",
    "ENFORCEMENT_ADVISORY_NO_TRIGGER_FINDING_ID",
    "ENFORCEMENT_MISSING_FINDING_ID",
    "ENFORCEMENT_UNKNOWN_ID_FINDING_ID",
    "FACT_MARKER",
    "FREEZE_MARKER_RE",
    "GUARD_INVENTORY_HEADER",
    "GUARD_INVENTORY_HEADING",
    "HIDDEN_UNICODE_FINDING_ID",
    "ID_AGENTS_MD_MISSING",
    "ID_CITATION_MISSING",
    "ID_CLAUDE_MD_MISSING",
    "ID_CMD_UNUSABLE",
    "ID_CORE_MISSING",
    "ID_DOMAIN",
    "ID_HEADING_MISSING",
    "ID_INSTRUCTION",
    "ID_INVENTORY",
    "ID_LANG_COVERAGE",
    "ID_MARKER_MISSING",
    "ID_MIGRATE",
    "ID_PENDING",
    "ID_PLACEHOLDER",
    "ID_PORTFOLIO",
    "ID_PROTECTED_RULE",
    "ID_SCHEMA_CONTENT",
    "ID_TIME_BUDGET",
    "ID_VOLATILE_EVIDENCE",
    "INAPPLICABLE_MARKER",
    "LANG_MARKER",
    "MANAGED_BLOCK_LINE_BUDGET",
    "MANAGED_BLOCK_LINE_BUDGET_FINDING_ID",
    "MEMORY_DEP_SIGNALS",
    "MEMORY_SIGNAL_PATHS",
    "MIGRATED_MARKER_PREFIX",
    "MIGRATED_MARKER_TEMPLATE",
    "MIGRATION_CANDIDATE_PATHS",
    "MIGRATION_DOCS_GLOB_DIR",
    "MIGRATION_HEADING_RECOGNIZERS",
    "OPT_OUT_MARKER",
    "PENDING_MARKER",
    "PENDING_SENTINEL",
    "PERF_DEP_SIGNALS",
    "PERF_SIGNAL_PATHS",
    "PLACEHOLDER_TOKENS",
    "POLICY_CONTRACT_VERSION",
    "POLICY_ID_PREFIX",
    "POLICY_OPEN_POINTS_REL_PATH",
    "POLICY_REMEDIATION_WRITES_REL_PATH",
    "POLICY_SCHEMA_MARKER",
    "PORTFOLIO_PATH",
    "PORTFOLIO_SCHEMA_VERSION",
    "PROJECT_AGENTS_MD_LINE_BUDGET",
    "PROJECT_AGENTS_MD_LINE_BUDGET_FINDING_ID",
    "PROTECTED_RULES",
    "RATCHET_DECLARATION_PHRASES",
    "RATCHET_UNCOVERED_FINDING_ID",
    "REQUIRED_HEADINGS",
    "RESEARCH_FRESHNESS_FINDING_ID",
    "RESEARCH_FRESHNESS_MAX_DAYS",
    "RETIRED_SCHEMA_RULE",
    "RETIRED_SCHEMA_WORDING",
    "REVIEW_MARKER",
    "SCHEMA_CHOICE_REL_PATH",
    "SCHEMA_VERSION",
    "SIGNIFICANT_HEADING_PREFIX",
    "SIGNIFICANT_NONEMPTY_LINE_THRESHOLD",
    "STARTER_TEMPLATE_TOKEN",
    "UI_FRAMEWORK_SIGNALS",
    "UX_APP_FRAMEWORKS",
    "UX_ROUTER_DEP_SIGNALS",
    "VERSION_SPECS",
    "PolicyVersionSpec",
    "core_files_for_version",
    "default_portfolio_schema_version_for_version",
    "frozen_policy_version",
    "guard_inventory_header_for_version",
    "is_allowed_frozen_version",
    "portfolio_schema_version_ladder",
    "spec_for_version",
    "supported_portfolio_schema_versions",
]
