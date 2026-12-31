from __future__ import annotations

import re
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Final

from ralph.git.private_key_text import redact_private_keys

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

NEVER_COMMITTED_SECRET_NAMES: Final[tuple[str, ...]] = (
    ".env",
    ".env.local",
    ".env.*.local",
    "secrets.yml",
    "credentials.json",
)
RECOGNIZED_SECRET_NAMES: Final[tuple[str, ...]] = (
    *NEVER_COMMITTED_SECRET_NAMES,
    "*.pem",
    "*.key",
    "id_rsa",
    "id_ed25519",
)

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


_NEEDS_ONE_OF: Final[Mapping[str, tuple[str, ...]]] = {
    "AWS access key": ("AKIA", "ABIA", "ACCA", "ASIA"),
    "GitHub personal access token": ("ghp_", "gho_", "ghu_", "ghs_", "ghr_"),
    "GitHub fine-grained token": ("github_pat_",),
    "Slack token": ("xox",),
}


def _values(content: str) -> Iterator[tuple[str, set[str]]]:
    for label, pattern in _PATTERNS:
        needed = _NEEDS_ONE_OF.get(label)
        if needed is None or any(text in content for text in needed):
            found = {match["value"] for match in pattern.finditer(content)}
            yield label, found - _DOCUMENTED_EXAMPLES


def _is_named(path: str, names: tuple[str, ...]) -> bool:
    basename = PurePosixPath(path.replace("\\", "/")).name
    return any(fnmatchcase(basename, name) for name in names)


def is_recognized_secret_path(path: str) -> bool:
    return _is_named(path, RECOGNIZED_SECRET_NAMES)


def is_never_committed_secret_path(path: str) -> bool:
    return _is_named(path, NEVER_COMMITTED_SECRET_NAMES)


def secret_labels(content: str) -> tuple[str, ...]:
    return tuple(label for label, values in _values(content) if values)


def redact_secrets(content: str) -> str:
    redacted = redact_private_keys(content)
    for label, values in list(_values(redacted)):
        for value in values:
            redacted = redacted.replace(value, f"[redacted: {label}]")
    return redacted


__all__ = [
    "NEVER_COMMITTED_SECRET_NAMES",
    "RECOGNIZED_SECRET_NAMES",
    "is_never_committed_secret_path",
    "is_recognized_secret_path",
    "redact_secrets",
    "secret_labels",
]
