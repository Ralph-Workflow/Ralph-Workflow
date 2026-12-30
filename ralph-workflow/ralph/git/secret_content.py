from __future__ import annotations

import re
from typing import Final

_DOCUMENTED_EXAMPLES: Final[frozenset[str]] = frozenset(
    {
        "AKIAIOSFODNN7EXAMPLE",
        "ASIAIOSFODNN7EXAMPLE",
        "AKIAI44QH8DHBEXAMPLE",
        "ASIAI44QH8DHBEXAMPLE",
        "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        "je7MtGbClwBF/2Zp9Utk/h3yCo8nvbEXAMPLEKEY",
    }
)

_QUOTES: Final[str] = r"[\\\"'`]*+"

_ASSIGNMENTS: Final[tuple[str, ...]] = (
    r"[ \t]*+(?:=>|[:=,>])[ \t]*+",
    r"[ \t]++",
    r"[ \t]*+:[ \t]*+[A-Za-z_][\w.\[\] |]{0,60}=[ \t]*+",
    r"[ \t]*+:[ \t]*+[|>][-+0-9]{0,2}[ \t]*+\r?\n[ \t]++",
    rf"[ \t]*+,?[ \t]*+(?:\r?\n[ \t]*+)?{_QUOTES}value{_QUOTES}[ \t]*+:[ \t]*+",
)

_PATTERNS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("AWS access key", re.compile(r"\b(?P<value>(?:AKIA|ABIA|ACCA|ASIA)[0-9A-Z]{16})\b")),
    (
        "AWS secret access key",
        re.compile(
            rf"(?i:aws_secret_access_key|secretaccesskey){_QUOTES}\]?(?:{'|'.join(_ASSIGNMENTS)})"
            rf"{_QUOTES}(?![0-9a-f]{{40}}\b)(?P<value>[A-Za-z0-9/+]{{40}})(?![A-Za-z0-9/+=])"
        ),
    ),
    (
        "GitHub personal access token",
        re.compile(r"\b(?P<value>(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{36,255})\b"),
    ),
    ("GitHub fine-grained token", re.compile(r"\b(?P<value>github_pat_[A-Za-z0-9_]{82})\b")),
    (
        "Private key PEM header",
        re.compile(r"(?P<value>-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----)"),
    ),
    (
        "Slack token",
        re.compile(r"\b(?P<value>xox[baprs]-[0-9]{10,13}-[0-9]{10,13}[a-zA-Z0-9-]*)\b"),
    ),
)


def secret_labels(content: str) -> tuple[str, ...]:
    return tuple(
        label
        for label, pattern in _PATTERNS
        if any(match["value"] not in _DOCUMENTED_EXAMPLES for match in pattern.finditer(content))
    )


_PRIVATE_KEY_BLOCK: Final[re.Pattern[str]] = re.compile(
    r"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----"
    r"(?:[^-]*-----END [A-Z ]*PRIVATE KEY-----)?"
)


def redact_secrets(content: str) -> str:
    redacted = _PRIVATE_KEY_BLOCK.sub("[redacted: private key]", content)
    for label, pattern in _PATTERNS:
        for value in {match["value"] for match in pattern.finditer(redacted)}:
            if value not in _DOCUMENTED_EXAMPLES:
                redacted = redacted.replace(value, f"[redacted: {label}]")
    return redacted


__all__ = ["redact_secrets", "secret_labels"]
