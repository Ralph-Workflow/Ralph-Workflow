from __future__ import annotations

import hashlib
import math
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ralph.testing._audit_baseline import head_tree
from ralph.testing._audit_content_set import read_tree
from ralph.testing._audit_scan_scope import require_files

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = [
    "AWS_ACCESS_KEY_ID_PATTERN",
    "GENERIC_SECRET_ASSIGNMENT_PATTERN",
    "GITHUB_FINE_GRAINED_TOKEN_PATTERN",
    "GITHUB_TOKEN_PATTERN",
    "PRIVATE_KEY_PEM_PATTERN",
    "SECRET_DETECTORS",
    "SECRET_SCAN_EXEMPTIONS",
    "SLACK_TOKEN_PATTERN",
    "SecretFinding",
    "audit_secret_roots",
    "audit_secret_scan",
    "fingerprint",
    "main",
    "scan_secret_lines",
]

SECRET_SCAN_EXEMPTIONS: frozenset[tuple[str, str, str]] = frozenset()

AWS_ACCESS_KEY_ID_PATTERN = re.compile(
    r"\b(?:AKIA|ASIA|ABIA|ACCA|AGPA|AIDA|AIPA|ANPA|ANVA|AROA)[0-9A-Z]{16}\b"
)

GITHUB_TOKEN_PATTERN = re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,255}\b")

GITHUB_FINE_GRAINED_TOKEN_PATTERN = re.compile(r"\bgithub_pat_[A-Za-z0-9]{22,255}\b")

PRIVATE_KEY_PEM_PATTERN = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )?PRIVATE KEY-----")

SLACK_TOKEN_PATTERN = re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")

GENERIC_SECRET_ASSIGNMENT_PATTERN = re.compile(
    r"(?i)\b(?P<key>api[_-]?key|secret[_-]?key|apikey|secret|password|passwd|pwd"
    r"|token|access[_-]?key|auth[_-]?token|private[_-]?key)\b"
    r"\s*[:=]\s*[\"'](?P<value>[^\"'\n]{8,})[\"']"
)

SECRET_DETECTORS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("aws-access-key-id", AWS_ACCESS_KEY_ID_PATTERN),
    ("github-token", GITHUB_TOKEN_PATTERN),
    ("github-fine-grained-token", GITHUB_FINE_GRAINED_TOKEN_PATTERN),
    ("private-key", PRIVATE_KEY_PEM_PATTERN),
    ("slack-token", SLACK_TOKEN_PATTERN),
)

PLACEHOLDER_MARKERS: frozenset[str] = frozenset(
    {
        "change-me",
        "changeme",
        "dummy",
        "example",
        "fake",
        "fixme",
        "lorem",
        "notreal",
        "placeholder",
        "redacted",
        "replace-me",
        "replaceme",
        "sample",
        "todo",
        "xxxx",
        "your-",
        "your_",
    }
)

TEMPLATE_VALUE_PATTERN = re.compile(
    r"^(?:\$\{[^}]*\}|\{\{[^}]*\}\}|<[^>]*>|\$[A-Za-z_][A-Za-z0-9_]*)$"
)

MIN_GENERIC_SECRET_LENGTH = 20

MIN_GENERIC_SECRET_ENTROPY = 3.2

MAX_CLI_ROOT_ARGUMENTS = 2


@dataclass(frozen=True)
class SecretFinding:
    file_path: str
    line: int
    category: str
    detail: str

    def __str__(self) -> str:
        return f"{self.file_path}:{self.line}: [{self.category}] {self.detail}"


def _regex_group_str(match: re.Match[str], group: str) -> str:
    value = match.group(group)
    if not isinstance(value, str):
        msg = "expected regex capture group to be str"
        raise TypeError(msg)
    return value


def _shannon_entropy(value: str) -> float:
    if not value:
        return 0.0
    counts = Counter(value)
    length = len(value)
    entropy = 0.0
    for count in counts.values():
        probability = count / length
        entropy -= probability * math.log2(probability)
    return entropy


def _is_placeholder(value: str) -> bool:
    stripped = value.strip()
    if not stripped:
        return True
    if TEMPLATE_VALUE_PATTERN.match(stripped):
        return True
    lowered = stripped.lower()
    return any(marker in lowered for marker in PLACEHOLDER_MARKERS)


def _looks_like_secret(value: str) -> bool:
    if len(value) < MIN_GENERIC_SECRET_LENGTH:
        return False
    if _is_placeholder(value):
        return False
    if not any(character.isdigit() for character in value):
        return False
    if not any(character.islower() for character in value):
        return False
    if not any(character.isupper() for character in value):
        return False
    return _shannon_entropy(value) >= MIN_GENERIC_SECRET_ENTROPY


def fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()[:12]


def _exempt(file_path: str, category: str, value: str) -> bool:
    return (file_path, category, fingerprint(value)) in SECRET_SCAN_EXEMPTIONS


def _new_line_numbers(baseline_text: str | None, current_text: str) -> set[int]:
    current_lines = current_text.splitlines()
    if baseline_text is None:
        return set(range(1, len(current_lines) + 1))
    remaining = Counter(baseline_text.splitlines())
    new_lines: set[int] = set()
    for index, line in enumerate(current_lines, start=1):
        if remaining.get(line, 0) > 0:
            remaining[line] -= 1
        else:
            new_lines.add(index)
    return new_lines


def scan_secret_lines(file_path: str, text: str, line_numbers: set[int]) -> list[SecretFinding]:
    findings: list[SecretFinding] = []
    lines = text.splitlines()
    for number in sorted(line_numbers):
        if number > len(lines):
            continue
        line = lines[number - 1]
        for category, pattern in SECRET_DETECTORS:
            for match in pattern.finditer(line):
                value = match.group(0)
                if category == "private-key" and pattern.fullmatch(line.strip()) is None:
                    continue
                if _is_placeholder(value):
                    continue
                if _exempt(file_path, category, value):
                    continue
                findings.append(
                    SecretFinding(
                        file_path=file_path,
                        line=number,
                        category=category,
                        detail=(
                            f"{category} detected (fingerprint {fingerprint(value)}); "
                            "the value is redacted from this report"
                        ),
                    )
                )
                break
        for match in GENERIC_SECRET_ASSIGNMENT_PATTERN.finditer(line):
            value = _regex_group_str(match, "value")
            if not _looks_like_secret(value):
                continue
            if _exempt(file_path, "generic-secret", value):
                continue
            key = _regex_group_str(match, "key")
            findings.append(
                SecretFinding(
                    file_path=file_path,
                    line=number,
                    category="generic-secret",
                    detail=(
                        f"high-entropy credential assigned to '{key}' "
                        f"(fingerprint {fingerprint(value)}); the value is redacted "
                        "from this report"
                    ),
                )
            )
    return findings


def audit_secret_scan(
    baseline: Mapping[str, str],
    current: Mapping[str, str],
) -> list[SecretFinding]:
    findings: list[SecretFinding] = []
    for path in sorted(current):
        current_text = current[path]
        baseline_text = baseline.get(path)
        line_numbers = _new_line_numbers(baseline_text, current_text)
        findings.extend(scan_secret_lines(path, current_text, line_numbers))
    findings.sort(key=lambda finding: (finding.file_path, finding.line, finding.category))
    return findings


def audit_secret_roots(baseline_root: Path, current_root: Path) -> list[SecretFinding]:
    baseline = read_tree(baseline_root)
    current = require_files(current_root, read_tree(current_root))
    return audit_secret_scan(baseline, current)


def _default_root() -> Path:
    return Path(__file__).parent.parent.parent


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if len(args) > MAX_CLI_ROOT_ARGUMENTS:
        sys.stderr.write(
            "Usage: python -m ralph.testing.audit_secret_scan [baseline_root] [current_root]\n"
        )
        return 2
    baseline_root: Path | None
    if len(args) == MAX_CLI_ROOT_ARGUMENTS:
        baseline_root = Path(args[0])
        current_root = Path(args[1])
    elif len(args) == 1:
        baseline_root = None
        current_root = Path(args[0])
    else:
        baseline_root = None
        current_root = _default_root()
    if not current_root.is_dir():
        sys.stderr.write(f"Error: audit root not found: {current_root}\n")
        return 2
    if baseline_root is None:
        resolved_baseline = head_tree(current_root)
        if resolved_baseline is None:
            sys.stderr.write(
                "Error: no committed baseline is available for this tree; pass <baseline_root> <current_root> explicitly.\n"
            )
            return 2
        baseline_root = resolved_baseline
    if not baseline_root.is_dir():
        sys.stderr.write(f"Error: audit root not found: {baseline_root}\n")
        return 2

    sys.stdout.write(
        f"Auditing secret scan (baseline diff): baseline={baseline_root} current={current_root}\n"
    )
    sys.stdout.write("\n")

    findings = audit_secret_roots(baseline_root, current_root)

    if findings:
        sys.stdout.write(f"SECRET-SCAN FINDINGS: {len(findings)} finding(s)\n")
        sys.stdout.write(str("=" * 72) + "\n")
        for finding in findings:
            sys.stdout.write(f"  {finding}\n")
        sys.stdout.write("\n")
        sys.stdout.write(
            "Secrets MUST NOT be committed. Remove the credential, rotate it, and inject it at runtime through the environment or a secret manager. Register a known false positive in SECRET_SCAN_EXEMPTIONS as (file, category, value fingerprint).\n"
        )
        return 1

    sys.stdout.write("No secret-scan findings.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
