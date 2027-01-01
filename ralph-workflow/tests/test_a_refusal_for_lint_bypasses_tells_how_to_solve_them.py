from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.phases.lint_bypass_reason import render_lint_bypass_reason
from ralph.project_policy import LintBypass, added_lint_bypasses

if TYPE_CHECKING:
    from pathlib import Path

_TYPED = "#" + " typed: false"
_ALLOW = "#[" + "allow("


def _added(path: str, text: str, old: str = "") -> list[LintBypass]:
    lines = text.removesuffix("\n").split("\n")
    header = [f"diff --git a/{path} b/{path}", f"--- a/{path}", f"+++ b/{path}"]
    diff = "\n".join([*header, f"@@ -0,0 +1,{len(lines)} @@", *(f"+{line}" for line in lines)])
    return added_lint_bypasses(diff, {path: old}.get, {path: text}.get)


def test_every_hit_is_named_with_its_file_and_line(tmp_path: Path) -> None:
    hits = [LintBypass(f"src/{at}.ts", at, "// @ts-ignore") for at in range(1, 121)]

    said = render_lint_bypass_reason(hits, tmp_path)

    assert "adds 120 lint or type-check bypass(es)" in said
    assert "- src/1.ts:1: // @ts-ignore\n" in said
    assert all(f"src/{at}.ts:{at}" in said for at in range(1, 121))
    assert "more" not in said


def test_thousands_of_hits_stay_readable_and_every_file_is_named(tmp_path: Path) -> None:
    hits = [LintBypass(f"src/{at % 50}.ts", at, "// @ts-ignore") for at in range(1, 5001)]

    said = render_lint_bypass_reason(hits, tmp_path)

    assert "adds 5000 lint or type-check bypass(es)" in said
    assert "src/0.ts: 94 more" in said
    assert all(f"src/{at}.ts" in said for at in range(50))
    assert len(said) < 12_000


def test_hits_in_thousands_of_files_stay_readable(tmp_path: Path) -> None:
    hits = [LintBypass(f"src/{at}.ts", at, "// @ts-ignore") for at in range(1, 5001)]

    said = render_lint_bypass_reason(hits, tmp_path)

    assert "and 4650 more in 4650 other files" in said
    assert len(said) < 16_000


def test_an_attribute_over_several_lines_is_shown_whole(tmp_path: Path) -> None:
    text = f'mod a;\n{_ALLOW}\n    clippy::too_many_arguments,\n    reason = "state"\n)]\nfn b() {{}}\n'

    said = render_lint_bypass_reason(_added("src/a.rs", text), tmp_path)

    assert f'- src/a.rs:2: {_ALLOW} clippy::too_many_arguments, reason = "state" )]\n' in said


def test_a_long_line_is_shortened(tmp_path: Path) -> None:
    said = render_lint_bypass_reason(
        [LintBypass("a.ts", 1, "// @ts-ignore " + "x " * 900)], tmp_path
    )

    assert " …\n" in said
    assert len(said) < 1500


@pytest.mark.parametrize(
    ("path", "old", "new", "place"),
    [
        ("mypy.ini", "[mypy]\n", "[mypy]\nignore_errors = True\n", "mypy.ini:2"),
        (".rubocop.yml", "A/B:\n  Max: 5\n", "C/D:\n  Max: 5\nA/B:\n  Max: 9\n", ".rubocop.yml:3"),
        ("pyproject.toml", "[tool.mypy]\nstrict = true\n", "[tool.mypy]\n", "pyproject.toml"),
    ],
)
def test_a_loosened_setting_names_its_line_if_it_has_one(
    tmp_path: Path, path: str, old: str, new: str, place: str
) -> None:
    said = render_lint_bypass_reason(_added(path, new, old), tmp_path)

    assert f"\n- {place}: " in said
    assert "put the old value back" in said


@pytest.mark.parametrize(
    ("marker", "advice"),
    [
        (_TYPED, "give the file the level that the project asks for"),
        ("#" + " type: ignore[arg-type]", "give the value the type that the checker expects"),
        ("// @ts-expect-error", "give the value the type that the checker expects"),
        ("#" + " mypy: ignore-errors", "give the value the type that the checker expects"),
        ("/* istanbul ignore next */", "add a test that runs this code"),
        ("#" + " noqa: F401", "the rule has nothing to report"),
        ("#" + " ruff: disable[F401]", "the rule has nothing to report"),
        ("#" + " pylint: disable=x", "the rule has nothing to report"),
        ("// eslint-disable-line", "the rule has nothing to report"),
        ("// biome-ignore lint: x", "the rule has nothing to report"),
        ("# rubocop:todo X", "the rule has nothing to report"),
        ("//nolint:errcheck", "the rule has nothing to report"),
        (f"{_ALLOW}dead_code)]", "the rule has nothing to report"),
        ('@SuppressWarnings("x")', "the rule has nothing to report"),
    ],
)
def test_each_kind_of_marker_gets_one_matching_advice(
    tmp_path: Path, marker: str, advice: str
) -> None:
    hits = [LintBypass("a", 1, marker), LintBypass("b", 2, marker)]

    solutions = render_lint_bypass_reason(hits, tmp_path).partition("What usually solves it:\n")[2]

    assert solutions.count("\n- ") == 0
    assert advice in solutions.splitlines()[0]
    assert "mentions" not in solutions


def test_a_command_of_the_project_is_no_rule_on_the_marker(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("Run mypy: make typecheck\n", encoding="utf-8")

    said = render_lint_bypass_reason(
        [LintBypass("a.py", 1, "#" + " mypy: ignore-errors")], tmp_path
    )

    assert "mentions" not in said


def test_a_rule_of_the_project_is_pointed_to(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text(
        f"# Rules\n\nUse `{_TYPED}` only for a documented limitation.\n", encoding="utf-8"
    )

    said = render_lint_bypass_reason([LintBypass("a_spec.rb", 1, _TYPED)], tmp_path)

    assert "AGENTS.md:3 mentions `typed: false`: follow it." in said
