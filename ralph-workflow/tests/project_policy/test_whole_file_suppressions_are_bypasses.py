from __future__ import annotations

import pytest

from ralph.project_policy import added_lint_bypasses

_RUFF = "#" + " ruff: noqa"
_FLAKE8 = "#" + " flake8: noqa"
_MYPY = "#" + " mypy: "
_NOQA = "#" + " noqa"
RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_a_marker_behind_a_lone_carriage_return_is_a_bypass": (
        "a bypass is now an object with file, line and text instead of a string; the test reads "
        "file and text from it and still expects the same value"
    ),
}


def _diff(path: str, first: int, *added: str) -> str:
    header = [f"diff --git a/{path} b/{path}", f"--- a/{path}", f"+++ b/{path}"]
    hunk = f"@@ -{first - 1},0 +{first},{len(added)} @@"
    return "\n".join([*header, hunk, *(f"+{line}" for line in added), ""])


def _shown(diff: str, path: str, text: str) -> list[str]:
    found = added_lint_bypasses(diff, {}.get, {path: text}.get)
    return [f"{bypass.path}: {bypass.text}" for bypass in found]


def _found(path: str, line: str) -> list[str]:
    return _shown(_diff(path, 1, line), path, f"{line}\n")


@pytest.mark.parametrize(
    "line",
    [
        _RUFF,
        f"{_RUFF}: F401, E501",
        "#" + "ruff:noqa",
        _FLAKE8,
        "#" + " flake8=noqa",
        f"{_FLAKE8}: E501",
        f"{_MYPY}ignore-errors",
        f"{_MYPY}ignore_errors = True",
        f"{_MYPY}strict, ignore-errors",
        f'{_MYPY}disable-error-code="attr-defined"',
    ],
)
@pytest.mark.parametrize("path", ["a.py", "a.pyi", "bin/tool"])
def test_a_marker_that_silences_a_whole_python_file_is_a_bypass(path: str, line: str) -> None:
    assert _found(path, line) == [f"{path}: {line}"]


@pytest.mark.parametrize(
    "line",
    [
        f"{_MYPY}strict",
        f"{_MYPY}disallow-any-expr, warn-unreachable",
        f"{_MYPY}ignore-errors=False",
        f"{_MYPY}no-ignore-errors",
        f"{_MYPY}enable-error-code=truthy-bool",
        "#" + " ruff: isort: split",
        f"planted = '{_RUFF}'",
        f"planted = '{_MYPY}ignore-errors'",
    ],
)
def test_a_line_that_silences_nothing_is_not_a_bypass(line: str) -> None:
    assert _found("a.py", line) == []


def test_a_file_that_already_holds_such_a_marker_can_still_be_changed() -> None:
    text = f"{_RUFF}\n{_MYPY}ignore-errors\nx = 1\n"

    assert added_lint_bypasses(_diff("a.py", 3, "x = 1"), {}.get, {"a.py": text}.get) == []


@pytest.mark.parametrize("path", ["a.py", "bin/tool"])
@pytest.mark.parametrize("marker", [_NOQA, _RUFF])
def test_a_marker_behind_a_lone_carriage_return_is_a_bypass(path: str, marker: str) -> None:
    diff = _diff(path, 1, f"x = 1\ny = 2  {marker}")

    assert _shown(diff, path, f"x = 1\ny = 2  {marker}\n") == [f"{path}: y = 2  {marker}"]


def test_the_rest_of_a_removed_line_and_the_next_file_are_not_added_lines() -> None:
    removed = "\n".join(
        [
            "diff --git a/a.py b/a.py",
            "--- a/a.py",
            "+++ b/a.py",
            "@@ -1 +1 @@",
            "-x = 1",
            f"y = 2  {_NOQA}",
            "+x = 2",
            "\\ No newline at end of file",
        ]
    )
    texts = {"a.py": "x = 2", "b.py": "z = 1\n"}

    assert added_lint_bypasses(f"{removed}\n{_diff('b.py', 1, 'z = 1')}", {}.get, texts.get) == []


def _found_inside_a_string(path: str, line: str) -> list[str]:
    text = f'planted = """\n{line}\n"""\n'
    return _shown(_diff(path, 2, line), path, text)


@pytest.mark.parametrize("path", ["tests/test_a.py", "a.pyi"])
@pytest.mark.parametrize(
    "line",
    [
        f"{_MYPY}ignore-errors",
        f"{_MYPY}strict, ignore_errors = True",
        f'{_MYPY}disable-error-code="attr-defined"',
        f"{_MYPY}Ignore-Errors",
        _FLAKE8,
        f"    {_FLAKE8}: E501, W291",
        f"{_FLAKE8} is refused",
        f"{_FLAKE8}s",
        "#" + " FLAKE8=NOQA",
    ],
)
def test_a_marker_that_its_tool_obeys_inside_a_string_is_a_bypass(path: str, line: str) -> None:
    (found,) = _found_inside_a_string(path, line)

    assert found.startswith(f"{path}: {line.strip()} (inside a string")
    assert "reads raw lines" in found
    assert r"write it with \n on one source line" in found


@pytest.mark.parametrize(
    "line",
    [
        f"    {_MYPY}ignore-errors",
        "#" + "mypy: ignore-errors",
        f"{_MYPY}ignore-errors=False",
        f"{_MYPY}no-ignore-errors",
        f"text {_FLAKE8}",
        "#" + "flake8: noqa",
        "#" + "  flake8: noqa",
        _RUFF,
        _NOQA,
    ],
)
def test_a_marker_that_its_tool_ignores_inside_a_string_is_not_a_bypass(line: str) -> None:
    assert _found_inside_a_string("a.py", line) == []


@pytest.mark.parametrize("marker", [f"{_MYPY}ignore-errors", _FLAKE8])
def test_escaped_test_text_on_one_source_line_is_not_a_bypass(marker: str) -> None:
    assert _found("tests/test_a.py", f'planted.write_text("import os\\n{marker}\\n")') == []
