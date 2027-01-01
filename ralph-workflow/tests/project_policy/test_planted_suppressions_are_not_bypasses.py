from __future__ import annotations

import pytest

from ralph.project_policy import added_lint_bypasses

_NOQA = "#" + " noqa"
_TYPE_IGNORE = "#" + " type: ignore"
_PLANTED = r'planted.write_text("# typed: strict\n# rubocop:disable Style/All\n", encoding="utf-8")'


def _diff(path: str, text: str) -> str:
    lines = text.removesuffix("\n").split("\n")
    header = [f"diff --git a/{path} b/{path}", "--- /dev/null", f"+++ b/{path}"]
    return "\n".join([*header, f"@@ -0,0 +1,{len(lines)} @@", *(f"+{line}" for line in lines)])


def _found(path: str, text: str) -> list[str]:
    found = added_lint_bypasses(_diff(path, text), {}.get, {path: text}.get)
    return [f"{bypass.path}: {bypass.text}" for bypass in found]


def test_a_violation_that_a_python_test_plants_for_a_guard_rail_is_not_a_bypass() -> None:
    assert _found("script/tests/test_audits.py", f"def test_it(planted):\n    {_PLANTED}\n") == []


@pytest.mark.parametrize(
    "text",
    [
        f'planted.write_text("import os  {_NOQA}")\n',
        f"planted = f'{{name}}  {_TYPE_IGNORE}'\n",
        f'planted = """\n# a comment\nimport os  {_NOQA}\n"""\n',
        'BAD = ["# pylint: disable=all", "# pyright: ignore"]  # both are refused\n',
    ],
)
def test_a_python_marker_inside_a_string_is_not_a_bypass(text: str) -> None:
    assert _found("tests/test_audits.py", text) == []


@pytest.mark.parametrize(
    ("path", "line"),
    [
        ("tests/test_a.py", "# eslint-disable, @ts-ignore and rubocop:disable are refused"),
        ("spec/audit_spec.rb", 'bad = "// eslint-disable-line"'),
        ("spec/audit_spec.rb", f'bad = "import os  {_NOQA}"'),
        ("src/audit.test.ts", "const bad = '# rubocop:disable all';"),
        ("cmd/audit_test.go", 'bad := "// @ts-ignore"'),
        ("src/audit.rs", 'let bad = "// eslint-disable";'),
        ("src/Audit.java", 'String bad = "# rubocop:disable all";'),
    ],
)
def test_a_marker_of_another_language_is_not_a_bypass(path: str, line: str) -> None:
    assert _found(path, f"{line}\n") == []


@pytest.mark.parametrize("path", ["a.py", "a.pyi", "a.pyw", "A.PY"])
@pytest.mark.parametrize(
    ("before", "line"),
    [
        ("", f"import os  {_NOQA}: F401"),
        ("", f'x = f("#")  {_NOQA}'),
        ("", f"x = f('a # b')  # why {_TYPE_IGNORE}[arg-type]"),
        ('x = """\n# text\n', f'"""  {_NOQA}: E501'),
        ('x = f"""{\n', f"y  {_TYPE_IGNORE}"),
        ("", f"x = f'{{y}} #'  {_NOQA}"),
        ("x = (\n", f"    y,  {_NOQA}"),
        ("\f\nclass A:\n", f"    x = 1  {_NOQA}"),
        ("x = 1 \\\n", f"    + 2  {_NOQA}"),
    ],
)
@pytest.mark.parametrize("ending", ["\n", "\r\n"])
@pytest.mark.parametrize("mark", ["", "\ufeff"])
def test_a_real_python_suppression_is_a_bypass(
    path: str, before: str, line: str, ending: str, mark: str
) -> None:
    after = {'x = f"""{\n': '}"""\n', "x = (\n": ")\n"}.get(before, "")
    text = mark + f"{before}{line}\n{after}".replace("\n", ending)

    assert _found(path, text) == [f"{path}: {line.strip()}"]


@pytest.mark.parametrize(
    "text",
    [
        f"x = ('{_NOQA}'\n",
        f"def f():\n    x = 1\n  y = '{_NOQA}'\n",
        f"x = 1\0\ny = '{_NOQA}'\n",
        f"x = 1\ry = 2\nz = '{_NOQA}'\n",
    ],
)
def test_a_marker_in_a_file_that_is_not_valid_python_is_a_bypass(text: str) -> None:
    assert len(_found("a.py", text)) == 1


def test_a_marker_is_a_bypass_when_the_file_does_not_match_the_diff() -> None:
    line = f"x = '{_NOQA}'"
    for new in (None, f"import os\n{line}\n", ""):
        assert added_lint_bypasses(_diff("a.py", line), {}.get, {"a.py": new}.get)


@pytest.mark.parametrize(
    "path", ["bin/tool", "a.html.erb", "a.py.j2", "a.js.erb", "a.vue", "a.yml", "Rakefile"]
)
@pytest.mark.parametrize("marker", [_NOQA, "# rubocop:disable all", "// eslint-disable-line"])
def test_a_file_of_unknown_language_is_checked_for_every_marker(path: str, marker: str) -> None:
    assert _found(path, f"x {marker}\n") == [f"{path}: x {marker}"]


@pytest.mark.parametrize(
    ("encoding", "value"),
    [("cp932", "表"), ("gbk", "乗"), ("big5", "功"), ("utf-7", "+ACc-")],
)
def test_a_suppression_hidden_by_the_declared_encoding_is_a_bypass(
    encoding: str, value: str
) -> None:
    first = f"# coding: {encoding}\n"
    line = f"q: int = '{value}'  {_TYPE_IGNORE}[assignment]  # it isn't an int\n"
    if encoding == "utf-7":
        line = line.replace(f"{value}'", value)
    data = (first + line).encode("ascii" if encoding == "utf-7" else encoding)

    assert len(_found("a.py", data.decode("utf-8", "replace"))) == 1


@pytest.mark.parametrize(
    "declaration",
    [
        "# coding: cp932\n",
        "\ufeff# coding: cp932\n",
        "# -*- coding: latin-1 -*-\n",
        "# vim: set fileencoding=iso-8859-15 :\n",
        "#!/usr/bin/env python\n# coding=Latin_1\n",
        "\n# coding: shift_jis\n",
        "# coding: no-such-encoding\n",
        "# coding: utf-8 coding: utf-7\n",
        "# coding: utf-8\n# coding=utf-7\n",
    ],
)
def test_a_marker_in_a_string_counts_when_the_file_declares_another_encoding(
    declaration: str,
) -> None:
    assert len(_found("a.py", f"{declaration}x = '{_NOQA}'\n")) == 1


@pytest.mark.parametrize(
    "start",
    [
        "# coding: utf-8\n",
        "\ufeff# coding: utf-8\n",
        "# -*- coding: UTF8 -*-\n",
        "# coding: utf-8-sig\n",
        "#!/usr/bin/env python\n# coding=us-ascii\n",
        "import os\n# coding: cp932\n",
        "# one\n# two\n# coding: cp932\n",
    ],
)
def test_a_marker_in_a_string_is_not_a_bypass_in_a_file_that_python_reads_as_utf_8(
    start: str,
) -> None:
    assert _found("a.py", f"{start}x = '{_NOQA}'\n") == []
