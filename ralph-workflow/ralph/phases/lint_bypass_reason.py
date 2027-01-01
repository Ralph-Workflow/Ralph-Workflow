from __future__ import annotations

import re
from collections import Counter
from textwrap import shorten
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from ralph.project_policy import LintBypass

_SHOWN_WITH_TEXT: Final = 40
_SHOWN_TEXT_CHARS: Final = 240
_SHOWN_WITH_LINE: Final = 300
_SHOWN_FILES: Final = 50

_SETTING_ADVICE: Final = (
    "A loosened setting: put the old value back and change the code that it reports."
)

_ADVICE: Final[tuple[tuple[re.Pattern[str], str], ...]] = (
    (
        re.compile(r"typed:\s*(?:false|ignore)"),
        "Sorbet level: give the file the level that the project asks for and fix what Sorbet "
        "then reports.",
    ),
    (
        re.compile(
            r"type:\s*ignore|pyright:\s*ignore|@ts-(?:ignore|expect-error|nocheck)"
            r"|ignore[-_]errors|disable[-_]error[-_]code",
            re.IGNORECASE,
        ),
        "Type-check marker: give the value the type that the checker expects, or check the value "
        "before it is used, and remove the marker.",
    ),
    (
        re.compile(r"(?:istanbul|c8)\s+ignore", re.IGNORECASE),
        "Coverage marker: add a test that runs this code and remove the marker.",
    ),
    (
        re.compile(
            r"noqa|ruff\s*:\s*disable|pylint:\s*disable|eslint-disable|biome-ignore"
            r"|rubocop:(?:disable|todo)|nolint|#\[allow\(|@SuppressWarnings",
            re.IGNORECASE,
        ),
        "Lint marker: change the code so that the rule has nothing to report and remove the "
        "marker.",
    ),
)

_PROJECT_RULES: Final[tuple[str, ...]] = (
    "AGENTS.md",
    "CLAUDE.md",
    "docs/ralph-workflow-policy/linting-policy.md",
    "docs/ralph-workflow-policy/typechecking-policy.md",
)


def render_lint_bypass_reason(bypasses: Sequence[LintBypass], repo_root: Path) -> str:
    shown = [
        f"- {_place(bypass)}: {shorten(bypass.text, width=_SHOWN_TEXT_CHARS, placeholder=' …')}"
        for bypass in bypasses[:_SHOWN_WITH_TEXT]
    ]
    others = bypasses[_SHOWN_WITH_TEXT:_SHOWN_WITH_LINE]
    if others:
        shown.append(f"- also: {', '.join(map(_place, others))}")
    shown += _counted_by_file(bypasses[_SHOWN_WITH_LINE:])
    return "\n".join(
        [
            f"The proposal adds {len(bypasses)} lint or type-check bypass(es):",
            *shown,
            "What usually solves it:",
            *(f"- {solution}" for solution in _solutions(bypasses, repo_root)),
            "Inline suppressions are forbidden, and a lint or type-check rule is disabled, "
            "narrowed, or suppressed only for code the project does not own and cannot change, "
            "generated code, or the narrow boundary to a foreign API with no type information "
            "(FFI). Never lower a rule, raise a threshold, or add an exclusion to make a check "
            "pass.",
        ]
    )


def _place(bypass: LintBypass) -> str:
    return bypass.path if bypass.line is None else f"{bypass.path}:{bypass.line}"


def _counted_by_file(bypasses: Sequence[LintBypass]) -> list[str]:
    if not bypasses:
        return []
    files = Counter(bypass.path for bypass in bypasses).most_common()
    counted = [f"{path}: {count} more" for path, count in files[:_SHOWN_FILES]]
    left = files[_SHOWN_FILES:]
    if left:
        hits = sum(count for _path, count in left)
        counted.append(f"and {hits} more in {len(left)} other files")
    return [f"- without line numbers: {', '.join(counted)}"]


def _solutions(bypasses: Sequence[LintBypass], repo_root: Path) -> list[str]:
    solutions: list[str] = []
    looked_up: set[tuple[str, str]] = set()
    for bypass in bypasses:
        if bypass.is_setting:
            solutions += [] if _SETTING_ADVICE in solutions else [_SETTING_ADVICE]
            continue
        for marker, advice in _ADVICE:
            for found in marker.finditer(bypass.text):
                named = " ".join(found.group().split())
                if (advice, named) in looked_up:
                    continue
                looked_up.add((advice, named))
                rule = _project_rule_on(named, repo_root)
                solution = (
                    advice if rule is None else f"{advice} {rule} mentions `{named}`: follow it."
                )
                solutions += [] if solution in solutions else [solution]
    return solutions


def _project_rule_on(marker: str, repo_root: Path) -> str | None:
    for name in _PROJECT_RULES:
        try:
            lines = (repo_root / name).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for number, line in enumerate(lines, start=1):
            if marker.lower() in line.lower():
                return f"{name}:{number}"
    return None


__all__ = ["render_lint_bypass_reason"]
