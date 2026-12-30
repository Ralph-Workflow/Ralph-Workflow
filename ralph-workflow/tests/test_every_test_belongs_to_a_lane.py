from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.test_suites import find_tests_outside_every_lane
from ralph.testing.audit_test_policy import audit_tests_directory

if TYPE_CHECKING:
    from pathlib import Path

pytest_plugins = ("pytester",)

_SMOKE_LANE = (
    "test-verification-smoke:\n"
    '\tpython -m pytest tests/test_laned_smoke.py -m "smoke and subprocess_e2e"\n\n'
    "test-verify-budget:\n"
    "\tpython -m pytest tests/test_budget.py\n"
)
_SMOKE = "pytest.mark.smoke"
_E2E = "pytest.mark.subprocess_e2e"


def _project(tmp_path: Path, name: str, body: str) -> Path:
    (tmp_path / "Makefile").write_text(_SMOKE_LANE, encoding="utf-8")
    target = tmp_path / "tests" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"import pytest\n\n{body}", encoding="utf-8")
    return tmp_path


def _module(*markers: str) -> str:
    return f"pytestmark = [{', '.join(markers)}]\n\ndef test_a() -> None: pass\n"


@pytest.mark.parametrize(
    ("name", "body"),
    [
        ("test_plain.py", "def test_a() -> None: pass\n"),
        ("test_e2e.py", _module(_E2E)),
        ("test_live.py", _module(_SMOKE, _E2E, "pytest.mark.live_agy")),
        ("test_required.py", _module(_SMOKE, _E2E, "pytest.mark.required_auto_integrate_e2e")),
        ("test_laned_smoke.py", _module(_SMOKE, _E2E)),
        ("test_budget.py", _module(_E2E, "pytest.mark.verify_budget_real_time")),
    ],
)
def test_a_test_that_some_lane_runs_is_accepted(tmp_path: Path, name: str, body: str) -> None:
    assert find_tests_outside_every_lane(_project(tmp_path, name, body)) == ()


@pytest.mark.parametrize(
    ("name", "body"),
    [
        ("test_module.py", _module(_SMOKE)),
        ("test_module_e2e.py", _module(_SMOKE, _E2E)),
        ("test_laned_smoke.py", _module(_SMOKE)),
        ("test_other_budget.py", _module(_E2E, "pytest.mark.verify_budget_real_time")),
        ("test_function.py", f"@{_SMOKE}\ndef test_a() -> None: pass\n"),
        ("test_class.py", f"@{_SMOKE}\nclass TestA:\n    def test_a(self) -> None: pass\n"),
    ],
)
def test_a_test_that_no_lane_runs_is_reported(tmp_path: Path, name: str, body: str) -> None:
    found = find_tests_outside_every_lane(_project(tmp_path, name, body))
    assert [path for path, _reason in found] == [f"tests/{name}"]


def test_the_test_policy_audit_fails_on_a_test_that_no_lane_runs(tmp_path: Path) -> None:
    project = _project(tmp_path, "test_parked.py", _module(_SMOKE))
    violations, _checked = audit_tests_directory(project / "tests", baseline={})
    assert [(v.category, v.file_path) for v in violations] == [
        ("no-lane", str(project / "tests" / "test_parked.py"))
    ]


_PASSING = "def test_a() -> None: pass\n"
_HOOK = "def pytest_collection_modifyitems(items):\n"
_MARKS_THE_SOURCE_HIDES = {
    "test_imported_mark.py": f"from pytest import mark\n@mark.smoke\n{_PASSING}",
    "test_imported_e2e.py": f"from pytest import mark\n@mark.subprocess_e2e\n{_PASSING}",
    "test_renamed.py": f"import pytest as pt\nparked = pt.mark.smoke\n@parked\n{_PASSING}",
    "suffix_test.py": f"from pytest import mark\npytestmark = mark.smoke\n{_PASSING}",
    "test_appended.py": f"import pytest\npytestmark = []\npytestmark += [{_SMOKE}]\n{_PASSING}",
    "test_testcase.py": (
        f"import pytest\nimport unittest\npytestmark = {_SMOKE}\n"
        "class TestA(unittest.TestCase):\n    def test_a(self) -> None: pass\n"
    ),
    "test_param.py": (
        f"import pytest\n@pytest.mark.parametrize('x', [1, pytest.param(2, marks={_SMOKE})])\n"
        "def test_a(x: int) -> None: pass\n"
    ),
}


def _run_shard(
    pytester: pytest.Pytester,
    files: dict[str, str],
    markers: str = "not subprocess_e2e and not smoke",
) -> pytest.RunResult:
    root = pytester.path
    (root / "Makefile").write_text(_SMOKE_LANE, encoding="utf-8")
    names = "\n".join(("smoke", "subprocess_e2e", "timeout_seconds"))
    pytester.makeini("[pytest]\nmarkers =\n" + "\n".join(f"    {n}" for n in names.split()))
    for name, body in files.items():
        target = root / "tests" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    paths = [f"tests/{name}" for name in files if not name.endswith("conftest.py")]
    manifest = root / "shard.txt"
    manifest.write_text("\n".join(paths), encoding="utf-8")
    return pytester.runpytest_inprocess(
        "tests",
        "-p",
        "ralph.testing.pytest_shard_manifest_plugin",
        "--ralph-shard-manifest",
        str(manifest),
        "-m",
        markers,
    )


def test_a_shard_fails_on_marks_that_the_source_does_not_show(pytester: pytest.Pytester) -> None:
    result = _run_shard(pytester, {"test_plain.py": _PASSING, **_MARKS_THE_SOURCE_HIDES})

    assert result.ret == pytest.ExitCode.USAGE_ERROR
    reported = "\n".join(result.errlines)
    assert "tests/test_plain.py" not in reported
    assert [name for name in _MARKS_THE_SOURCE_HIDES if f"tests/{name}" not in reported] == []


@pytest.mark.parametrize(
    "rule",
    [
        f"{_HOOK}    name = 'smoke'\n    items[0].add_marker(name)\n",
        f"{_HOOK}    items[:] = items[1:]\n",
        f"{_HOOK}    items[0].config.hook.pytest_deselected(items=[items[0]])\n    del items[0]\n",
        "collect_ignore = ['test_dropped.py']\n",
        "def pytest_ignore_collect(collection_path):\n"
        "    return True if collection_path.name == 'test_dropped.py' else None\n",
    ],
)
def test_a_shard_fails_when_a_conftest_drops_a_test(pytester: pytest.Pytester, rule: str) -> None:
    result = _run_shard(
        pytester,
        {"conftest.py": rule, "test_dropped.py": _PASSING, "test_kept.py": _PASSING},
    )

    assert result.ret == pytest.ExitCode.USAGE_ERROR
    reported = "\n".join(result.errlines)
    assert "tests/test_dropped.py" in reported
    assert "tests/test_kept.py" not in reported


def test_a_shard_leaves_tests_of_another_lane_to_it(pytester: pytest.Pytester) -> None:
    result = _run_shard(
        pytester,
        {
            "test_mixed.py": f"import pytest\n{_PASSING}@{_E2E}\ndef test_b() -> None: pass\n",
            "test_laned_smoke.py": f"import pytest\n{_module(_SMOKE, _E2E)}",
            "test_skipped.py": "import pytest\npytest.skip('no', allow_module_level=True)\n",
        },
    )

    result.assert_outcomes(passed=1, skipped=1, deselected=2)


def test_the_subprocess_shard_checks_its_own_tests(pytester: pytest.Pytester) -> None:
    result = _run_shard(
        pytester,
        {
            "test_e2e.py": f"import pytest\nfrom pytest import mark\npytestmark = {_E2E}\n"
            f"{_PASSING}@mark.smoke\ndef test_parked() -> None: pass\n",
        },
        markers="subprocess_e2e and not smoke",
    )

    assert result.ret == pytest.ExitCode.USAGE_ERROR
    assert "test_parked" in "\n".join(result.errlines)
