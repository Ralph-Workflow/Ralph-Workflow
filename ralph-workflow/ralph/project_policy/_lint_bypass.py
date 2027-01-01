from __future__ import annotations

import codecs
import io
import re
import tokenize
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Final

from ralph.project_policy._config_comparison import config_loosened

if TYPE_CHECKING:
    from collections.abc import Callable

type Read = Callable[[str], str | None]
type AddedLine = tuple[int, str]


@dataclass(frozen=True)
class LintBypass:
    path: str
    line: int | None
    text: str
    is_setting: bool = False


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

_SAVED_DATA_SUFFIXES: Final[tuple[str, ...]] = (".jsonl", ".ndjson", ".csv", ".tsv", ".log")

_EXEMPT_FILES: Final[tuple[str, ...]] = ("db/schema.rb", "db/structure.sql")

_PYTHON_SUFFIXES: Final[tuple[str, ...]] = (".py", ".pyi", ".pyw")

_ENCODINGS_READ_AS_UTF_8: Final[frozenset[str]] = frozenset({"utf-8", "ascii"})

_ENCODING_DECLARATION_RE: Final[re.Pattern[str]] = re.compile(r"coding[:=]")

_LANGUAGES: Final[tuple[tuple[tuple[str, ...], str], ...]] = (
    (
        (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"),
        r"eslint-disable|@ts-(?:ignore|expect-error|nocheck)|(?:istanbul|c8)\s+ignore"
        r"|biome-ignore",
    ),
    (
        (".rb", ".rbi", ".rake", ".gemspec", ".ru"),
        r"rubocop:(?:disable|todo)|#\s*(?-i:typed:\s*(?:false|ignore))(?!\S)",
    ),
    (
        _PYTHON_SUFFIXES,
        r"#\s*noqa\b|#\s*type:\s*ignore|pyright:\s*ignore|pylint:\s*disable"
        r"|^\s*#\s*(?-i:ruff\s*:\s*disable)\s*\[\s*[^\s\]]"
        r"|#\s*ruff\s*[:=]\s*noqa\b|#\s*flake8\s*[:=]\s*noqa"
        r"|#\s*mypy:[^\n]*(?<!no[-_])\b(?:ignore[-_]errors|disable[-_]error[-_]code)\b"
        r"(?!\s*=\s*(?:false|no|off|0)\b)",
    ),
    ((".go",), r"//\s*nolint\b"),
    ((".rs",), r"#\[allow\("),
    ((".java",), r"@SuppressWarnings"),
)

_MARKERS_OF_ANY_LANGUAGE: Final[re.Pattern[str]] = re.compile(
    "|".join(markers for _suffixes, markers in _LANGUAGES), re.IGNORECASE
)

_MARKERS_BY_SUFFIX: Final[dict[str, re.Pattern[str]]] = {
    suffix: re.compile(markers, re.IGNORECASE)
    for suffixes, markers in _LANGUAGES
    for suffix in suffixes
}

_OBEYED_INSIDE_A_PYTHON_STRING: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(
        r"^# mypy: (?:.*,)?\s*(?i:ignore[-_]errors|disable[-_]error[-_]code)\s*"
        r"(?:=(?!\s*(?i:false|no|off|0)\b)|,|$)"
    ),
    re.compile(r"^\s*# flake8[:=]\s*noqa", re.IGNORECASE),
)

_STRING_NOTE: Final[str] = (
    " (inside a string, but the tool reads raw lines, so this switches the check off for the "
    "whole file; if it is test text, write it with \\n on one source line)"
)

_SORBET_LEVEL_RE: Final[re.Pattern[str]] = re.compile(
    r"# *typed: *(?:ignore|false|true|strict|strong)(?=[ \r\n]|\Z)"
)

_LONGEST_ATTRIBUTE: Final[int] = 30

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
    in_added_line = False
    for line in diff_text.split("\n"):
        if line.startswith("diff --git "):
            number = 0
        elif hunk := _HUNK_RE.match(line):
            number = int(hunk.group(1))
            in_added_line = False
        elif not number and line.startswith("--- "):
            old_path = line[4:].strip().removeprefix("a/")
        elif not number and line.startswith("+++ "):
            files.append((line[4:].strip().removeprefix("b/"), old_path, [], []))
        elif number and line.startswith("+"):
            files[-1][2].append((number, line[1:].removeprefix("\ufeff")))
            number += 1
            in_added_line = True
        elif number and line.startswith("-"):
            files[-1][3].append(line[1:])
            in_added_line = False
        elif number and in_added_line and line and not line.startswith("\\"):
            files[-1][2].append((number, line))
            number += 1
    return files


def _python_comments(text: str) -> dict[int, str] | None:
    if "\r" in text.replace("\r\n", "\n"):
        return None
    first_two_lines = "\n".join(text.split("\n")[:2])
    if sum(1 for _ in _ENCODING_DECLARATION_RE.finditer(first_two_lines)) > 1:
        return None
    comments: dict[int, str] = {}
    try:
        declared, _lines = tokenize.detect_encoding(io.BytesIO(text.encode()).readline)
        if codecs.lookup(declared).name not in _ENCODINGS_READ_AS_UTF_8:
            return None
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            if token.type == tokenize.COMMENT:
                comments[token.start[0]] = token.string
    except (tokenize.TokenError, SyntaxError, ValueError):
        return None
    return comments


def _inline_suppressions(path: str, added: list[AddedLine], read_new: Read) -> list[LintBypass]:
    suffix = PurePosixPath(path).suffix.lower()
    markers = _MARKERS_BY_SUFFIX.get(suffix, _MARKERS_OF_ANY_LANGUAGE)
    marked = [entry for entry in added if markers.search(entry[1])]
    if not marked:
        return []
    text = read_new(path)
    lines = [] if text is None else [line.removesuffix("\r") for line in text.split("\n")]
    comments = None
    if text is not None and suffix in _PYTHON_SUFFIXES:
        comments = _python_comments(text)
    sorbet_level_at = _line_of_the_sorbet_level(path, text)
    found: list[LintBypass] = []
    for number, line in marked:
        note = ""
        is_here = lines[number - 1 : number] == [line.removesuffix("\r")]
        if comments is not None and is_here:
            suppresses = markers.search(comments.get(number, "")) is not None
            if not suppresses and any(
                obeyed.search(line) for obeyed in _OBEYED_INSIDE_A_PYTHON_STRING
            ):
                suppresses, note = True, _STRING_NOTE
        else:
            suppresses = _may_suppress(line, number, text, markers)
        if is_here and _is_only_a_later_sorbet_level(line, number, sorbet_level_at, markers):
            continue
        if suppresses:
            shown = _whole_attribute(line, lines[number - 1 :] if is_here else [line])
            found.append(LintBypass(path, number, f"{shown}{note}"))
    return found


def _line_of_the_sorbet_level(path: str, text: str | None) -> int | None:
    if path.lower().endswith(".erb"):
        return 0
    first = None if text is None else _SORBET_LEVEL_RE.search(text)
    return None if text is None or first is None else text.count("\n", 0, first.start()) + 1


def _is_only_a_later_sorbet_level(
    line: str, number: int, level_at: int | None, markers: re.Pattern[str]
) -> bool:
    return (
        level_at is not None
        and number != level_at
        and all(_SORBET_LEVEL_RE.match(line, at.start()) for at in markers.finditer(line))
    )


def _whole_attribute(line: str, text_from_here: list[str]) -> str:
    if "#[allow(" not in line or ")]" in line:
        return line.strip()
    parts: list[str] = []
    for part in text_from_here[:_LONGEST_ATTRIBUTE]:
        parts.append(part.strip())
        if ")]" in part:
            break
    return " ".join(parts) or line.strip()


def _may_suppress(line: str, number: int, text: str | None, markers: re.Pattern[str]) -> bool:
    if text is None or any(
        introducer in line[: marker.end()]
        for marker in markers.finditer(line)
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
) -> list[LintBypass]:
    loosens = _config_kind(path.rsplit("/", 1)[-1])
    if loosens is None:
        return []
    try:
        settings = config_loosened(
            path, old_path, read_old, read_new, lambda name: _exempt(name.lstrip("./"))
        )
    except (ValueError, TypeError, RecursionError):
        return [
            LintBypass(path, number, line.strip(), is_setting=True)
            for number, line in added
            if loosens(line, removed)
        ]
    return [
        LintBypass(path, _line_of_the_setting(setting, added), setting, is_setting=True)
        for setting in settings
    ]


def _line_of_the_setting(setting: str, added: list[AddedLine]) -> int | None:
    name = setting.split(" ", 1)[0]
    for key in (name, name.rsplit(".", 1)[-1]):
        at = [number for number, line in added if line.strip(" \t'\"").startswith(key)]
        if len(at) == 1:
            return at[0]
    return None


def _without_bom(read: Read) -> Read:
    def read_plain(path: str) -> str | None:
        text = read(path)
        return None if text is None else text.removeprefix("\ufeff")

    return read_plain


def added_lint_bypasses(diff_text: str, read_old: Read, read_new: Read) -> list[LintBypass]:
    read_old, read_new = _without_bom(read_old), _without_bom(read_new)
    found: list[LintBypass] = []
    for path, old_path, added, removed in _files(diff_text):
        if path == "/dev/null" or path.lower().endswith(_PROSE_SUFFIXES) or _exempt(path):
            continue
        if not path.lower().endswith(_SAVED_DATA_SUFFIXES):
            found.extend(_inline_suppressions(path, added, read_new))
        found.extend(_loosened(path, old_path, added, removed, read_old, read_new))
    return found


__all__ = ["LintBypass", "added_lint_bypasses"]
