from __future__ import annotations

import difflib

import pytest

from ralph.project_policy import added_lint_bypasses

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_loosening_a_lint_or_type_check_configuration_is_a_bypass": (
        "The check compares whole files by rule, so each case now states the old and new file."
    ),
    "test_strengthening_rules_prose_and_generated_or_vendored_code_are_not_bypasses": (
        "The check compares whole files by rule, so each case now states the old and new file."
    ),
}

_NOQA = "#" + " noqa"
_TYPE_IGNORE = "#" + " type: ignore"


_GEM = "inherit_gem:\n  rubocop-rails-omakase: rubocop.yml\n"


def _found(path: str, old: str | None, new: str, **others: str) -> list[str]:
    before = others if old is None else {**others, path: old}
    changed = difflib.unified_diff(
        (old or "").splitlines(), new.splitlines(), f"a/{path}", f"b/{path}", n=0, lineterm=""
    )
    diff = "\n".join([f"diff --git a/{path} b/{path}", *changed])
    found = added_lint_bypasses(diff, before.get, {**others, path: new}.get)
    return [f"{bypass.path}: {bypass.text}" for bypass in found]


@pytest.mark.parametrize(
    ("path", "line"),
    [
        ("app/javascript/route.tsx", "  // eslint-disable-next-line no-explicit-any"),
        ("app/javascript/route.tsx", "/* eslint-disable */"),
        ("app/javascript/route.tsx", "go(/a'b/, `x${y}`); // eslint-disable-line no-eval"),
        ("app/javascript/route.tsx", "      {/* eslint-disable-next-line no-eval */}"),
        ("app/javascript/route.tsx", "<p>Don't use `</p>; // @ts-ignore"),
        ("app/javascript/route.tsx", "if (x) /it's/.test(y); // @ts-ignore"),
        ("app/javascript/page.vue", "<!-- eslint-disable vue/no-v-html -->"),
        ("app/javascript/route.tsx", "  // @ts-ignore"),
        ("app/javascript/route.tsx", "  // @ts-expect-error legacy"),
        ("src/a.ts", "// @ts-nocheck"),
        ("src/a.ts", "  /* istanbul ignore next */"),
        ("src/a.ts", "  // biome-ignore lint/suspicious: x"),
        ("app/models/user.rb", "  def go # rubocop:disable Metrics/MethodLength"),
        ("app/models/user.rb", "# typed: false"),
        ("ralph/x.py", f"import os  {_NOQA}: F401"),
        ("ralph/x.py", f"x = f()  {_TYPE_IGNORE}[arg-type]"),
        ("ralph/x.py", f'x = f("{_NOQA}")  {_NOQA}'),
        ("ralph/x.py", "x = f()  # pyright: ignore"),
        ("ralph/x.py", "# pylint: disable=too-many-branches"),
        ("app/javascript/route.tsx", "<p>Don't</p> // eslint-disable-line -- can't fix"),
        ("app/javascript/route.tsx", "<A {...p} /> // @ts-ignore"),
        ("app/javascript/route.tsx", "<a>https://e.com</a> {/* eslint-disable-line x */}"),
        ("app/models/user.rb", "count /2 # rubocop:disable all"),
        ("app/models/user.rb", "  #{x # rubocop:disable all"),
        ("ralph/x.py", "# pylint: disable-all"),
        ("app/javascript/route.tsx", "const t = `open ${a // @ts-ignore"),
        ("src/a.ts", "// eslint-disable no-eval"),
        ("app/views/a.json.jbuilder", "json.x 1 # rubocop:disable Style/X"),
        ("a.podspec", "x = 1 # rubocop:disable Style/X"),
        ("tasks/a.thor", "x = 1 # rubocop:disable Style/X"),
        ("fastlane/Fastfile", "x = 1 # rubocop:disable Style/X"),
        ("Vagrantfile", "x = 1 # rubocop:disable Style/X"),
        ("app/views/a.html.erb", "<% x # rubocop:disable Style/X %>"),
        ("app/views/a.html.erb", "<script>/* eslint-disable */</script>"),
        ("public/a.html", "<script>go() // eslint-disable-line</script>"),
        ("app/javascript/a.vue", "go(); // @ts-ignore"),
        ("bin/tool", f"x = f()  {_NOQA}"),
        ("ralph/broken.py", f"x = f('  {_NOQA}"),
        ("cmd/main.go", "x := y //nolint:errcheck"),
        ("src/lib.rs", "#[allow(clippy::too_many_lines)]"),
        ("src/A.java", '@SuppressWarnings("unchecked")'),
    ],
)
def test_an_added_inline_suppression_is_a_bypass(path: str, line: str) -> None:
    assert _found(path, "", f"{line}\n") == [f"{path}: {line.strip()}"]


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("script/audit.py", '("comments/no-use", re.compile(r"eslint-disable"))\n'),
        ("script/audit.rb", "BAD = /rubocop:(disable|todo)/\n"),
        ("script/audit.rb", 'BAD = "rubocop:disable"\n'),
        ("src/audit.ts", "/* done */\nconst bad = /@ts-ignore/;\n"),
        ("config/rules.json", '{"pattern": "eslint-disable"}\n'),
    ],
)
def test_a_marker_that_no_comment_can_contain_is_not_a_bypass(path: str, text: str) -> None:
    assert _found(path, "", text) == []


@pytest.mark.parametrize(
    "text",
    [
        "/*\n  eslint-disable no-eval\n*/\n",
        "<!--\n  eslint-disable no-eval\n-->\n",
        "/*/\n  eslint-disable no-eval */\n",
        "a(); /* b */ /*\n\n  eslint-disable no-eval */\n",
    ],
)
def test_a_suppression_inside_an_open_block_comment_is_a_bypass(text: str) -> None:
    assert len(_found("src/page.vue", "", text)) == 1


@pytest.mark.parametrize(
    ("path", "text", "finding"),
    [
        ("pyproject.toml", "[tool.mypy\nignore_errors = true\n", "ignore_errors = true"),
        ("mypy.ini", "ignore_errors = True\n", "ignore_errors = True"),
        ("tsconfig.json", '// x\n{\n"strict": false,\n}', '"strict": false,'),
        (".rubocop.yml", "A/B: [\n  Enabled: false\n", "Enabled: false"),
        (".rubocop.yml", "A/B:\n  Max: <%= x %>\nC/D:\n  Max: 90\n", "Max: 90"),
    ],
)
def test_a_configuration_that_cannot_be_parsed_is_checked_by_line(
    path: str, text: str, finding: str
) -> None:
    for prefix in ("", "\ufeff"):
        assert _found(path, "", prefix + text) == [f"{path}: {finding}"]


@pytest.mark.parametrize("mark", ["", "\ufeff"])
def test_a_byte_order_mark_does_not_hide_a_loosened_rule(mark: str) -> None:
    for path, old, new in (
        ("pyproject.toml", "[tool.mypy]\n", "[tool.mypy]\nignore_errors = true\n"),
        ("mypy.ini", "[mypy]\n", "[mypy]\nignore_errors = True\n"),
        ("tsconfig.json", "{}", '{"compilerOptions": {"strict": false}}'),
        (".rubocop.yml", "A/B:\n  Max: 5\n", "A/B:\n  Max: 9\n"),
    ):
        assert len(_found(path, mark + old, mark + new)) == 1
        assert _found(path, old, mark + old) == []


_RUFF = "[tool.ruff.lint]\n"
_MYPY = "[tool.mypy]\n"


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        ("eslint.config.ts", "", "rules: {\n 'max-lines': 'off',\n}"),
        ("eslint.config.ts", "'max-lines': ['error', 500],", "'max-lines': ['off', 500],"),
        ("eslint.config.ts", "", '    "complexity": 0,'),
        ("eslint.config.ts", "ignores: ['vendor'],", "ignores: ['vendor', 'src/legacy'],"),
        ("eslint.config.ts", "", '["no-x"]: "off",'),
        ("eslint.config.ts", "", 'r["no-x"] = "off";'),
        ("eslint.config.ts", "", 'const level = "off";\nrules: { "no-x": level },'),
        ("eslint.config.ts", "", '"no-x": strict ? "error" : "off",'),
        ("eslint.config.ts", "", 'config.ignores = ["src/legacy"];'),
        ("eslint.config.ts", "", 'ignores: [\n  ...legacy,\n  "vendor",\n],'),
        (
            "eslint.config.ts",
            "files: ['spec/**'],\nrules: { 'no-x': 'off' },",
            "files: ['src/**'],\nrules: {'no-x': 'off' },",
        ),
        (".eslintrc.json", '{"rules": {}}', '{"rules": {"no-eval": "off"}}'),
        (".rubocop.yml", "", "Metrics/MethodLength:\n  Enabled: false\n"),
        (".rubocop.yml", "A/B:\n  Max: 100\n", "A/B:\n  Max: 400\n"),
        (".rubocop.yml", "A/B:\n  Max: 9\nC/D:\n  Max: 90\n", "A/B:\n  Max: 80\nC/D:\n  Max: 90\n"),
        (".rubocop.yml", "", "Metrics/MethodLength:\n  Max: 50\n"),
        (".rubocop.yml", "A/B:\n  Max: 17.5\n", "A/B:\n  Max: 90.5\n"),
        (".rubocop.yml", f"{_GEM}A/B:\n  Max: 10\n", f"{_GEM}A/B:\n  Max: 500\n"),
        (".rubocop.yml", _GEM, f"{_GEM}A/B:\n  Max: 500\n"),
        (".rubocop.yml", _GEM, f"{_GEM}A/B: {{ Max: 500 }}\n"),
        (
            ".rubocop.yml",
            f"{_GEM}A/B:\n  Enabled: true\n",
            f"{_GEM}A/B:\n  Enabled: true\n  Max: 9\n",
        ),
        (".rubocop.yml", "", "---\n  A/B:\n    Enabled: false\n"),
        (
            "pyproject.toml",
            "",
            '[[tool.mypy.overrides]]\nmodule = "a"\nignore_errors = true\n'
            '[[tool.mypy.overrides]]\nmodule = "a"\nstrict = true\n',
        ),
        ("pyproject.toml", "", '[tool.deptry.per_rule_ignores]\n"DEP002" = ["x"]\n'),
        (".flake8", "", "[flake8]\nper-file-ignores =\n  a.py: E1\n  b.py: E1\n"),
        ("tsconfig.json", "{}", '// x\n{"compilerOptions": {"strict": false,}}'),
        (".rubocop_todo.yml", "", "A/B:\n  Max: 90\n"),
        ("tsconfig.json", '{"compilerOptions": {}}', '{"compilerOptions": {"strict": false}}'),
        (
            "tsconfig.json",
            '{"compilerOptions": {"strict": true}}',
            '{"compilerOptions": {"strict": true, /* x */ "noImplicitAny": false,}}',
        ),
        ("tsconfig.json", '{"compilerOptions": {"strict": true}}', '{"compilerOptions": {}}'),
        ("pyproject.toml", _MYPY, f"{_MYPY}ignore_missing_imports = true\n"),
        ("pyproject.toml", f"{_MYPY}strict = true\n", _MYPY),
        (
            "pyproject.toml",
            f"{_MYPY}strict = true\n",
            f'{_MYPY}strict = true\n[[tool.mypy.overrides]]\nmodule = "a"\nignore_errors = true\n',
        ),
        ("pyproject.toml", _RUFF, f'{_RUFF}extend-ignore = ["TRY003"]\n'),
        ("pyproject.toml", _RUFF, f'{_RUFF}[tool.ruff.lint.per-file-ignores]\n"a/*" = ["E1"]\n'),
        (
            "pyproject.toml",
            "[tool.ruff.lint.mccabe]\nmax-complexity = 10\n",
            "[tool.ruff.lint.mccabe]\nmax-complexity = 20\n",
        ),
        (
            "pyproject.toml",
            f'{_RUFF}extend-select = ["B"]\n',
            f'{_RUFF}extend-select = ["B"]\nignore = ["F401"]\n',
        ),
        ("pyproject.toml", "", '[tool.pyright]\nignore = ["src"]\n'),
        ("pyproject.toml", "", '[tool.other]\nignore = ["X1"]\n'),
        ("ruff.toml", "", '[lint]\nignore = ["E501"]\n'),
        ("setup.cfg", "[mypy]\n", "[mypy]\nignore_errors = True\n"),
        ("mypy.ini", "[mypy]\n", "[mypy]\n[mypy-a.*]\nfollow_imports = skip\n"),
        (".flake8", "[flake8]\nignore = E1\n", "[flake8]\nignore = E1, W5\n"),
        (".pylintrc", "[MAIN]\n", "[MAIN]\ndisable=too-many-args\n"),
    ],
)
def test_loosening_a_lint_or_type_check_configuration_is_a_bypass(
    path: str, old: str, new: str
) -> None:
    assert _found(path, old, new)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        ("docs/ralph-workflow-policy/linting-policy.md", "", f"Never add `{_NOQA}`."),
        ("CHANGELOG.md", "", "- removed the last `eslint-disable`"),
        ("app/javascript/route.tsx", "", "const label = 'disable the button';"),
        (".rubocop.yml", "A/B:\n  Max: 100\n", "A/B:\n  Max: 50\n"),
        (".rubocop.yml", "A/B:\n  Enabled: false\n", "A/B:\n  Enabled: true\n  Max: 900\n"),
        ("eslint.config.ts", "", "    'max-lines': ['error', 500],"),
        ("eslint.config.ts", "'max-lines': ['error', 500],", "'max-lines': ['error', 400],"),
        ("eslint.config.ts", "'no-eval': 'off',", "'no-eval': 'error',"),
        ("eslint.config.ts", "", "  ignores: ['vendor/**', 'app/assets/builds/**'],"),
        (".rubocop.yml", "", "AllCops:\n  Exclude:\n    - 'db/schema.rb'\n"),
        ("pyproject.toml", _RUFF, f"{_RUFF}[tool.ruff.lint.mccabe]\nmax-complexity = 20\n"),
        ("pyproject.toml", f'{_RUFF}ignore = ["E1", "E2"]\n', f'{_RUFF}ignore = [\n  "E1",\n]\n'),
        ("pyproject.toml", _MYPY, f"{_MYPY}strict = true\n"),
        ("sorbet/rbi/gems/json@3.3.2.rbi", "", "# typed: false"),
        ("vendor/lib/thing.js", "", "// eslint-disable-next-line"),
        ("app/javascript/generated/api.ts", "", "// @ts-nocheck"),
    ],
)
def test_strengthening_rules_prose_and_generated_or_vendored_code_are_not_bypasses(
    path: str, old: str, new: str
) -> None:
    assert _found(path, old, new) == []


def test_switching_on_thresholds_that_a_gem_keeps_off_is_not_a_bypass() -> None:
    limits = (
        ("ClassLength", 500),
        ("ModuleLength", 500),
        ("MethodLength", 50),
        ("CyclomaticComplexity", 10),
    )
    added = "".join(f"\nMetrics/{cop}:\n  Enabled: true\n  Max: {limit}\n" for cop, limit in limits)

    assert _found(".rubocop.yml", _GEM, _GEM + added) == []


def test_a_threshold_looser_than_its_inherited_value_is_a_bypass() -> None:
    parent = {"config/base.yml": "Metrics/MethodLength:\n  Max: 20\n"}
    inherit = "inherit_from: config/base.yml\n"

    def with_limit(limit: int) -> list[str]:
        new = f"{inherit}Metrics/MethodLength:\n  Max: {limit}\n"
        return _found(".rubocop.yml", inherit, new, **parent)

    assert with_limit(30) == [".rubocop.yml: Metrics/MethodLength Max: 30 (was 20)"]
    assert with_limit(15) == []


def test_a_nested_configuration_is_compared_with_the_one_that_applied_before() -> None:
    root = {".rubocop.yml": "A/B:\n  Max: 10\n"}
    limit = "A/B:\n  Enabled: true\n  Max: 500\n"
    raised = ["app/.rubocop.yml: A/B Max: 500 (was 10)"]

    assert (
        _found("app/.rubocop.yml", None, f"inherit_from: ../.rubocop.yml\n{limit}", **root)
        == raised
    )
    assert _found("app/.rubocop.yml", None, limit, **root) == raised
    assert _found("app/.rubocop.yml", None, limit.replace("500", "9"), **root) == []


def test_each_bypass_names_its_file_and_line() -> None:
    assert _found("src/a.ts", "", "ok();\n  // @ts-ignore\n") == ["src/a.ts: // @ts-ignore"]


@pytest.mark.parametrize(
    "inherited",
    [
        "inherit_gem:\n  rubocop-shopify: rubocop.yml\n",
        "inherit_gem:\n  rubocop-rails-omakase: rubocop.yml\n  other: rubocop.yml\n",
        "inherit_from: https://example.com/rubocop.yml\n",
        "inherit_from: missing.yml\n",
    ],
)
def test_a_new_limit_over_values_that_cannot_be_read_is_a_bypass(inherited: str) -> None:
    new = f"{inherited}A/B:\n  Enabled: true\n  Max: 400\n"

    assert _found(".rubocop.yml", inherited, new) == [".rubocop.yml: Max: 400"]


@pytest.mark.parametrize("value", ['["x"]', "{ a = 1 }", "7", "true", "nan", '"x"'])
@pytest.mark.parametrize(
    "setting",
    [
        "follow_imports",
        "ignore_errors",
        "strict",
        "ignore",
        "disable",
        "per-file-ignores",
        "max-complexity",
        "line-length",
    ],
)
def test_a_value_of_an_unexpected_type_falls_back_to_the_lines(setting: str, value: str) -> None:
    loose = "[tool.x]\nignore_errors = true\n"
    for old in (loose, f"{loose}{setting} = 5\n", f'{loose}{setting} = ["y"]\n'):
        if setting != "ignore_errors":
            _found("pyproject.toml", old, f"{loose}{setting} = {value}\n")


@pytest.mark.parametrize("value", ["{ a = 1 }", "[{ a = 1 }]", "true", "7"])
def test_an_ignore_setting_of_an_unexpected_type_is_reported(value: str) -> None:
    new = f"{_RUFF}ignore = {value}\n"

    assert _found("pyproject.toml", _RUFF, new) == [f"pyproject.toml: ignore = {value}"]


def test_an_unexpected_type_does_not_hide_a_loosened_rule() -> None:
    new = '[tool.mypy]\nfollow_imports = ["x"]\nignore_errors = true\n'

    assert _found("pyproject.toml", "", new) == ["pyproject.toml: ignore_errors = true"]


@pytest.mark.parametrize("value", ["[x]", "{a: 1}", "7", "true", "null", ".nan", "x"])
@pytest.mark.parametrize(
    "setting", ["inherit_from", "inherit_gem", "AllCops", "A/B", "Enabled", "Max"]
)
def test_an_unexpected_rubocop_value_does_not_hide_a_disabled_rule(
    setting: str, value: str
) -> None:
    line = f"C/D:\n  {setting}: {value}\n" if setting in {"Enabled", "Max"} else ""
    top = "" if line else f"{setting}: {value}\n"

    found = _found(".rubocop.yml", "C/D:\n  Max: 5\n", f"{top}{line}E/F:\n  Enabled: false\n")

    assert any("Enabled: false" in finding for finding in found)
