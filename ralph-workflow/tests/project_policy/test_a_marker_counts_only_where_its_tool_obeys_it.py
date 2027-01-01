from __future__ import annotations

import pytest

from ralph.project_policy import added_lint_bypasses

_FALSE = "#" + " typed: false"
_TRUE = "#" + " typed: true"
_DISABLE = "#" + " ruff: disable"
_ENABLE = "#" + " ruff: enable"


def _lines(path: str, text: str) -> list[int | None]:
    lines = text.removesuffix("\n").split("\n")
    header = [f"diff --git a/{path} b/{path}", "--- /dev/null", f"+++ b/{path}"]
    diff = "\n".join([*header, f"@@ -0,0 +1,{len(lines)} @@", *(f"+{line}" for line in lines)])
    return [bypass.line for bypass in added_lint_bypasses(diff, {}.get, {path: text}.get)]


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("sorbet/rbi/shims/helper.rbi", f"{_TRUE}\n#\n# is a `{_FALSE}` file, and RSpec does\n"),
        ("spec/sigils/policy_spec.rb", f"{_TRUE}\n# The file is pinned at {_FALSE} because\n"),
        ("spec/a_spec.rb", f"# even in a `{_FALSE}` file\n{_TRUE}\n"),
        ("app/views/blocked.html.erb", f"<%{_FALSE} - views cannot be checked %>\n"),
        ("artifacts/scout_transcript.jsonl", f'{{"role":"tool","text":"{_FALSE}\\n\\n# Run"}}\n'),
        ("artifacts/reviewer_transcript.jsonl", f'{{"text":"a_spec.rb-1- {_FALSE}\\nb"}}\n'),
        ("log/export.ndjson", f'{{"text":"import os  #{" noqa"}"}}\n'),
        ("log/lint.csv", "a.ts,1,// eslint-disable-line\n"),
    ],
)
def test_a_marker_that_no_tool_obeys_is_not_a_bypass(path: str, text: str) -> None:
    assert _lines(path, text) == []


@pytest.mark.parametrize(
    ("path", "text", "line"),
    [
        ("spec/a_spec.rb", f"{_FALSE}\n\nRSpec.describe(A)\n", 1),
        ("bin/build-css", f"#!/usr/bin/env ruby\n{_FALSE}\n", 2),
        ("lib/tasks/a.rake", f"{_FALSE}\n{_TRUE}\n", 1),
        ("app/a.rb", f"X = 1 {_FALSE}\n{_TRUE}\n", 1),
        ("app/a.rb", f"# pinned at {_FALSE} because\n{_TRUE}\n", 1),
        ("app/a.rb", f"{_TRUE}\nx # rubocop:disable Style/X {_FALSE}\n", 2),
    ],
)
def test_the_level_that_sorbet_obeys_is_a_bypass(path: str, text: str, line: int) -> None:
    assert _lines(path, text) == [line]


@pytest.mark.parametrize(
    "ignored",
    [
        "#\ttyped: true",
        f"{_TRUE}\t",
        "#\u00a0typed: true",
        "#" + " typed:\u00a0true",
        f"{_TRUE}\u2028",
        "foo(1, #\n typed: true\n)",
    ],
)
def test_a_level_that_sorbet_does_not_read_hides_no_later_one(ignored: str) -> None:
    text = f"{ignored}\n{_FALSE}\n"

    assert _lines("app/a.rb", text) == [ignored.count("\n") + 2]


def test_a_carriage_return_above_the_level_does_not_hide_it() -> None:
    diff = f"diff --git a/a.rb b/a.rb\n--- a/a.rb\n+++ b/a.rb\n@@ -1,0 +2 @@\n+{_FALSE}\n"
    text = f"# a\nb\n{_FALSE}\nx=1\n"

    found = added_lint_bypasses(diff, {}.get, {"a.rb": text}.get)

    assert [bypass.text for bypass in found] == [_FALSE]


def test_a_carriage_return_above_an_attribute_does_not_change_its_text() -> None:
    added = "#[" + "allow("
    diff = f"diff --git a/a.rs b/a.rs\n--- a/a.rs\n+++ b/a.rs\n@@ -1,0 +2 @@\n+{added}\n"
    text = f"// a\nb\n{added}\ndead_code\n)]\n"

    (found,) = added_lint_bypasses(diff, {}.get, {"a.rs": text}.get)

    assert found.text == added


@pytest.mark.parametrize("path", ["a.py", "a.pyi", "bin/tool"])
@pytest.mark.parametrize(
    "marker",
    [
        f"{_DISABLE}[F401]",
        f"{_DISABLE}[F401, E501] because",
        f"{_DISABLE} [F401]",
        "#" + "ruff:disable[F401]",
        f"    {_DISABLE}[F401]",
    ],
)
def test_a_range_that_ruff_leaves_out_is_a_bypass(path: str, marker: str) -> None:
    text = f"x = 1\n{marker}\nimport os\n{_ENABLE}[F401]\n"

    assert _lines(path, text) == [2]


@pytest.mark.parametrize(
    "line",
    [
        f"{_ENABLE}[F401]",
        _DISABLE,
        f"{_DISABLE}[]",
        f"# see {_DISABLE}[F401]",
        "#" + " RUFF: disable[F401]",
        "#" + " ruff: DISABLE[F401]",
        f'planted = """\n{_DISABLE}[F401]\n"""',
    ],
)
def test_a_form_that_ruff_does_not_obey_is_not_a_bypass(line: str) -> None:
    assert _lines("a.py", f"{line}\n") == []
