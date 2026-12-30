from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

from ralph.project_policy._config_comparison import config_loosened

if TYPE_CHECKING:
    from collections.abc import Callable

type Read = Callable[[str], str | None]
type AddedLine = tuple[int, str]

_PROSE_SUFFIXES: Final[tuple[str, ...]] = (".md", ".rst", ".txt", ".adoc")

_EXEMPT_SEGMENTS: Final[tuple[str, ...]] = (
    "vendor/",
    "node_modules/",
    "third_party/",
    "generated/",
    "__generated__/",
    "app/assets/builds/",
    "sorbet/rbi/gems/",
    "sorbet/rbi/annotations/",
    "sorbet/rbi/dsl/",
)

_EXEMPT_SUFFIXES: Final[tuple[str, ...]] = ("_pb2.py", "_pb2.pyi", ".gen.ts", ".gen.go")

_EXEMPT_FILES: Final[tuple[str, ...]] = ("db/schema.rb", "db/structure.sql")

_INLINE_SUPPRESSION_RE: Final[re.Pattern[str]] = re.compile(
    r"eslint-disable|@ts-(?:ignore|expect-error|nocheck)|(?:istanbul|c8)\s+ignore"
    r"|biome-ignore|rubocop:(?:disable|todo)|#\s*typed:\s*(?:false|ignore)"
    r"|#\s*noqa\b|#\s*type:\s*ignore|pyright:\s*ignore|pylint:\s*disable"
    r"|//\s*nolint\b|#\[allow\(|@SuppressWarnings",
    re.IGNORECASE,
)

_COMMENT_INTRODUCERS: Final[tuple[str, ...]] = ("#", "//", "/*", "*", "<!--", "--", "%")

_OPEN_COMMENT_RES: Final[tuple[re.Pattern[str], ...]] = tuple(
    re.compile(rf"{opening}.*?(?:{closing}|(\Z))", re.DOTALL)
    for opening, closing in ((r"/\*", r"\*/"), ("<!--", "-->"))
)

_HUNK_RE: Final[re.Pattern[str]] = re.compile(r"^@@ -\S+ \+(\d+)")

_ESLINT_OFF_RE: Final[re.Pattern[str]] = re.compile(
    r"""['"]off['"]|:\s*0\s*,?\s*$|:\s*\[\s*(?:['"]off['"]|0)\b"""
)

_QUOTED_RE: Final[re.Pattern[str]] = re.compile(r"""['"]([^'"]+)['"]""")

_TS_STRICT_OFF_RE: Final[re.Pattern[str]] = re.compile(
    r'"(?:strict|noImplicitAny|strictNullChecks|strictFunctionTypes|strictBindCallApply'
    r"|strictPropertyInitialization|noImplicitThis|noImplicitReturns|alwaysStrict"
    r"|useUnknownInCatchVariables|noUncheckedIndexedAccess|exactOptionalPropertyTypes"
    r'|checkJs)"\s*:\s*false'
)

_PY_CONFIG_LOOSENING_RE: Final[re.Pattern[str]] = re.compile(
    r"ignore_missing_imports\s*=\s*true|ignore_errors\s*=\s*true"
    r"|follow_imports\s*=\s*['\"]?(?:silent|skip)|disallow_untyped_defs\s*=\s*false"
    r"|\bstrict\s*=\s*false|^\s*(?:extend-)?ignore\s*=|per-file-ignores"
    r"""|^\s*['"][^'"]+['"]\s*=\s*\[""",
    re.IGNORECASE,
)

_RUBOCOP_DISABLED_RE: Final[re.Pattern[str]] = re.compile(r"^\s*Enabled:\s*false\b")

_RUBOCOP_MAX_RE: Final[re.Pattern[str]] = re.compile(r"^\s*Max:\s*(\d+)\b")

_PY_CONFIG_FILES: Final[tuple[str, ...]] = (
    "pyproject.toml",
    "setup.cfg",
    "mypy.ini",
    ".mypy.ini",
    "ruff.toml",
    ".ruff.toml",
    ".flake8",
    "tox.ini",
    ".pylintrc",
    "pyrightconfig.json",
)


def _exempt(path: str) -> bool:
    return (
        any(segment in f"/{path}" for segment in (f"/{s}" for s in _EXEMPT_SEGMENTS))
        or path.endswith(_EXEMPT_SUFFIXES)
        or path in _EXEMPT_FILES
    )


def _names_only_exempt_paths(line: str) -> bool:
    quoted: list[str] = [str(match.group(1)) for match in _QUOTED_RE.finditer(line)]
    return bool(quoted) and all(_exempt(glob.lstrip("./")) for glob in quoted)


def _eslint_loosening(line: str, _removed: list[str]) -> bool:
    if "ignores" in line:
        return not _names_only_exempt_paths(line)
    return bool(_ESLINT_OFF_RE.search(line))


def _tsconfig_loosening(line: str, _removed: list[str]) -> bool:
    return bool(_TS_STRICT_OFF_RE.search(line))


def _python_config_loosening(line: str, _removed: list[str]) -> bool:
    if not _PY_CONFIG_LOOSENING_RE.search(line):
        return False
    return not _names_only_exempt_paths(line.split("=", 1)[0])


def _rubocop_loosening(line: str, removed: list[str]) -> bool:
    if _RUBOCOP_DISABLED_RE.search(line):
        return True
    raised = _RUBOCOP_MAX_RE.search(line)
    if raised is None:
        return False
    previous = [int(m.group(1)) for old in removed if (m := _RUBOCOP_MAX_RE.search(old))]
    return not previous or int(raised.group(1)) > min(previous)


def _config_kind(name: str) -> Callable[[str, list[str]], bool] | None:
    if name.startswith(("eslint.config", ".eslintrc")):
        return _eslint_loosening
    if name.startswith("tsconfig") and name.endswith(".json"):
        return _tsconfig_loosening
    if name in _PY_CONFIG_FILES:
        return _python_config_loosening
    if name.startswith(".rubocop") and name.endswith((".yml", ".yaml")):
        return _rubocop_loosening
    return None


def _files(diff_text: str) -> list[tuple[str, str, list[AddedLine], list[str]]]:
    files: list[tuple[str, str, list[AddedLine], list[str]]] = []
    old_path = ""
    number = 0
    for line in diff_text.split("\n"):
        if line.startswith("diff --git "):
            number = 0
        elif hunk := _HUNK_RE.match(line):
            number = int(hunk.group(1))
        elif not number and line.startswith("--- "):
            old_path = line[4:].strip().removeprefix("a/")
        elif not number and line.startswith("+++ "):
            files.append((line[4:].strip().removeprefix("b/"), old_path, [], []))
        elif number and line.startswith("+"):
            files[-1][2].append((number, line[1:].removeprefix("\ufeff")))
            number += 1
        elif number and line.startswith("-"):
            files[-1][3].append(line[1:])
    return files


def _suppresses(line: str, number: int, text: str | None) -> bool:
    markers = [*_INLINE_SUPPRESSION_RE.finditer(line)]
    if not markers:
        return False
    if text is None or any(
        introducer in line[: marker.end()]
        for marker in markers
        for introducer in _COMMENT_INTRODUCERS
    ):
        return True
    before = "\n".join(text.split("\n")[: number - 1])
    return "@SuppressWarnings" in line or any(
        comment.group(1) is not None
        for pattern in _OPEN_COMMENT_RES
        for comment in pattern.finditer(before)
    )


def _loosened(
    path: str,
    old_path: str,
    added: list[AddedLine],
    removed: list[str],
    read_old: Read,
    read_new: Read,
) -> list[str]:
    loosens = _config_kind(path.rsplit("/", 1)[-1])
    if loosens is None:
        return []
    try:
        return config_loosened(
            path, old_path, read_old, read_new, lambda name: _exempt(name.lstrip("./"))
        )
    except (ValueError, TypeError, RecursionError):
        return [line.strip() for _number, line in added if loosens(line, removed)]


def _without_bom(read: Read) -> Read:
    def read_plain(path: str) -> str | None:
        text = read(path)
        return None if text is None else text.removeprefix("\ufeff")

    return read_plain


def added_lint_bypasses(diff_text: str, read_old: Read, read_new: Read) -> list[str]:
    read_old, read_new = _without_bom(read_old), _without_bom(read_new)
    found: list[str] = []
    for path, old_path, added, removed in _files(diff_text):
        if path == "/dev/null" or path.lower().endswith(_PROSE_SUFFIXES) or _exempt(path):
            continue
        marked = [entry for entry in added if _INLINE_SUPPRESSION_RE.search(entry[1])]
        text = read_new(path) if marked else None
        found.extend(
            f"{path}: {line.strip()}" for number, line in marked if _suppresses(line, number, text)
        )
        found.extend(
            f"{path}: {loosened}"
            for loosened in _loosened(path, old_path, added, removed, read_old, read_new)
        )
    return found


__all__ = ["added_lint_bypasses"]
