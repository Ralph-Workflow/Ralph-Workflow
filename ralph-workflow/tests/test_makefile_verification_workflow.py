from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from ralph import test_suites as test_suites_module
from ralph import verify as verify_module

REPO_ROOT = Path(__file__).resolve().parents[1]

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_live_agy_suite_timeout_is_a_secondary_cap": (
        "2dc833829 removed all Makefile comments under the comment-free source policy, so the "
        "comment this test also looked for cannot exist; the 600 s default stays pinned here and "
        "test_test_live_agy_target_uses_live_agy_marker pins the target that applies it"
    ),
    "test_install_make_smoke_is_an_explicit_authoritative_target": (
        "the real-PTY completion file ran twice in make verify, once in the required shard and "
        "once in the smoke step; the test now requires that no required file is in the smoke step"
    ),
    "VERIFY_BUDGET_SUITE_TIMEOUT_SECONDS default pinned at 270": (
        "the real-time oracle's make test now runs under the 225 s combined hang cap "
        "(three times the raised 75 s wall budget) instead of a 120 s subprocess timeout, "
        "so the oracle's outer cap rises from 150 to 270 s; the test still pins the exact default"
    ),
    "test_test_verify_budget_target_runs_only_real_time_test body pin updated": (
        "the same target body is still pinned exactly, still running only "
        "tests/test_verify_budget_real_time.py under ralph.verify_timeout; the "
        "pinned suite-timeout variable changed to "
        "VERIFY_BUDGET_SUITE_TIMEOUT_SECONDS so the 60s default no longer "
        "SIGKILLs the oracle before it can observe the budget"
    ),
}
MAKEFILE_PATH = REPO_ROOT / "Makefile"


def _target_body(name: str) -> list[str]:
    lines = MAKEFILE_PATH.read_text(encoding="utf-8").splitlines()
    body: list[str] = []
    in_target = False

    for line in lines:
        if not in_target:
            if line.startswith(f"{name}:"):
                in_target = True
            continue

        if not line.startswith("\t"):
            break

        body.append(line.strip())

    if not body:
        raise AssertionError(f"target {name!r} not found")

    return body


def _assert_all_lines_contain(body: list[str], needles: list[str]) -> None:
    assert all(all(needle in line for needle in needles) for line in body)


def test_verify_target_delegates_to_wrapper_module() -> None:
    verify_body = _target_body("verify")

    assert verify_body == ["@uv run python -m ralph.verify"]


def test_test_target_uses_maintained_suite_runner() -> None:
    test_body = _target_body("test")

    assert test_body == ["$(RUN_PYTHON) -m ralph.test_suites"]


def test_run_python_uses_uv_managed_interpreter() -> None:
    makefile_text = MAKEFILE_PATH.read_text(encoding="utf-8")

    assert "RUN_PYTHON = uv run --locked --project . python" in makefile_text


def test_makefile_unconditionally_selects_the_project_virtual_environment() -> None:
    makefile_text = MAKEFILE_PATH.read_text(encoding="utf-8")

    assert "export VIRTUAL_ENV := $(abspath .venv)" in makefile_text
    assert "ifneq ($(wildcard .venv/pyvenv.cfg),)" not in makefile_text


def test_default_worker_count_preserves_verify_budget_headroom() -> None:
    makefile_text = MAKEFILE_PATH.read_text(encoding="utf-8")

    assert "PYTEST_WORKERS ?= auto" in makefile_text


def test_install_targets_delegate_to_the_installer() -> None:
    makefile_text = MAKEFILE_PATH.read_text(encoding="utf-8")

    assert _target_body("install") == ["$(RUN_PYTHON) -m ralph.install --build"]
    assert _target_body("stable") == ["$(RUN_PYTHON) -m ralph.install --stable"]
    assert _target_body("dev") == ["$(RUN_PYTHON) -m ralph.install"]
    assert re.search(r"^install-dev: dev$", makefile_text, re.MULTILINE)


def test_install_targets_use_a_locked_uv_project_environment() -> None:
    makefile_text = MAKEFILE_PATH.read_text(encoding="utf-8")

    assert "RUN_PYTHON = uv run --locked --project . python" in makefile_text


def test_install_targets_preflight_missing_uv_without_invoking_uv() -> None:
    for target in ("install", "dev", "stable"):
        assert re.search(
            rf"^{target}: uv-preflight$", MAKEFILE_PATH.read_text(encoding="utf-8"), re.MULTILINE
        )

    preflight_body = _target_body("uv-preflight")
    assert "command -v uv" in preflight_body[0]
    assert "docs.astral.sh/uv/getting-started/installation/" in preflight_body[0]


def test_install_targets_preflight_uv_version_before_outer_uv_run() -> None:
    preflight = _target_body("uv-preflight")[0]

    assert "--version" in preflight
    assert "awk" in preflight
    assert "0.7.0" in preflight


def test_docs_target_builds_html_into_single_canonical_output_tree() -> None:
    docs_body = _target_body("docs")

    assert len(docs_body) == 1
    assert "uv run --extra docs sphinx-build" in docs_body[0]
    assert " docs/sphinx docs/sphinx/_build/html " in f" {docs_body[0]} "
    assert "docs/sphinx/build/html" not in docs_body[0]


def test_test_cov_single_parallel_invocation_with_coverage() -> None:
    test_cov_body = _target_body("test-cov")

    assert len(test_cov_body) == 3
    assert "--cov=ralph" in test_cov_body[1]
    assert "--cov-report=" in test_cov_body[1]
    assert "-n $(PYTEST_WORKERS)" in test_cov_body[1]
    assert "--dist worksteal" in test_cov_body[1]
    assert '"not subprocess_e2e and not smoke"' in test_cov_body[1]
    assert "python -m pytest tests/ -q" in test_cov_body[1]
    assert "uv run coverage report --data-file=.coverage.pytest --fail-under=80" in test_cov_body[2]


def test_lint_targets_use_uv_managed_ruff() -> None:
    assert _target_body("lint") == ["uv run ruff check ralph/ tests/"]
    assert _target_body("fmt") == ["uv run ruff format ralph/ tests/"]
    assert _target_body("format-check") == ["uv run ruff format --check ralph/ tests/"]
    assert _target_body("ruff-fix") == ["uv run ruff check --fix ralph/ tests/"]


def test_makefile_exposes_explicit_unit_and_integration_targets() -> None:
    unit_body = _target_body("test-unit")
    integration_body = _target_body("test-integration")

    assert unit_body == ["uv run --locked --project . python -m ralph.test_suites --profile unit"]
    assert integration_body == [
        "uv run --locked --project . python -m ralph.test_suites --profile integration"
    ]


def test_makefile_exposes_static_test_fast_target() -> None:
    assert _target_body("test-fast") == [
        "uv run --locked --project . python -m ralph.test_suites --profile fast"
    ]


def test_focused_make_targets_do_not_duplicate_pytest_orchestration() -> None:
    for target in ("test-unit", "test-integration", "test-fast"):
        body = _target_body(target)
        assert len(body) == 1
        assert "ralph.test_suites" in body[0]
        assert "python -m pytest" not in body[0]
        assert "ralph.verify_timeout" not in body[0]


def test_verification_smoke_uses_configurable_bounded_parallel_workers() -> None:
    makefile_text = MAKEFILE_PATH.read_text(encoding="utf-8")
    body = _target_body("test-verification-smoke")
    assert len(body) == 1
    assert "VERIFICATION_SMOKE_WORKERS ?= 8" in makefile_text
    assert "-n $(VERIFICATION_SMOKE_WORKERS) --dist worksteal" in body[0]
    assert '"smoke and subprocess_e2e"' in body[0]


def test_multimodal_smoke_uses_configurable_bounded_parallel_workers() -> None:
    makefile_text = MAKEFILE_PATH.read_text(encoding="utf-8")
    body = _target_body("test-multimodal-smoke")
    assert len(body) == 1
    assert "MULTIMODAL_SMOKE_WORKERS ?= 8" in makefile_text
    assert "-n $(MULTIMODAL_SMOKE_WORKERS) --dist worksteal" in body[0]
    assert '"smoke and subprocess_e2e"' in body[0]


def test_visual_smoke_runs_only_its_smoke_marked_fixture_judge() -> None:
    capture_body = _target_body("test-visual-capture")
    assert len(capture_body) == 1
    assert "tests/test_visual_capture.py" in capture_body[0]
    assert "tests/test_visual_capture_lifecycle.py" in capture_body[0]
    assert "tests/test_mcp_server_multimodal_tool_visibility_1.py" in capture_body[0]

    smoke_body = _target_body("test-visual-smoke")
    assert len(smoke_body) == 1
    assert "tests/test_visual_smoke.py" in smoke_body[0]
    assert "test-visual-capture" not in smoke_body[0]


def test_test_subprocess_e2e_uses_maintained_explicit_file_selector() -> None:
    assert _target_body("test-subprocess-e2e") == [
        "$(RUN_PYTHON) -m ralph.test_suites --subprocess-e2e"
    ]


def test_install_make_smoke_is_an_explicit_authoritative_target() -> None:
    assert _target_body("test-install-make-smoke") == [
        '$(RUN_PYTHON) -m pytest tests/test_install_make_smoke.py -q -m "smoke and subprocess_e2e"'
    ]
    assert any(
        label == "make test-verification-smoke"
        and command == "make"
        and args == ("test-verification-smoke",)
        and timeout == verify_module._TOTAL_TEST_HANG_CAP_SECONDS
        for label, command, args, timeout in verify_module._VERIFY_STEPS
    )

    aggregate = _target_body("test-verification-smoke")
    assert len(aggregate) == 1
    assert all(
        path in aggregate[0]
        for path in (
            "tests/test_install_make_smoke.py",
            "tests/test_smoke_multimodal_end_to_end.py",
            "tests/test_visual_smoke.py",
        )
    )
    assert not [
        path
        for path in test_suites_module.REQUIRED_AUTO_INTEGRATE_E2E_FILES
        if path in aggregate[0]
    ], "a required file already runs in make test and must not run a second time here"
    assert '-m "smoke and subprocess_e2e"' in aggregate[0]
    charged = {
        verify_module._VERIFY_STEPS[index][0] for index in verify_module._BUDGET_TRACKED_STEPS
    }
    assert charged == {"make test", "make test-verification-smoke"}


@pytest.mark.timeout_seconds(5)
def test_make_verify_excludes_paid_agy_markers() -> None:
    expression = test_suites_module._VERIFICATION_MARK_EXPRESSION

    assert "not subprocess_e2e" in expression
    assert "not smoke" in expression
    smoke_bearing_steps = {
        "make test-verification-smoke",
    }
    for label, _command, args, _timeout in verify_module._VERIFY_STEPS:
        is_smoke_step = label in smoke_bearing_steps
        for field in (label, *args):
            forbidden = {"agy", "live_agy"} if is_smoke_step else {"agy", "smoke", "live_agy"}
            assert all(token not in field for token in forbidden), (
                f"verify step {label!r} arg {field!r} contains a forbidden token; "
                f"only the smoke-bearing steps {sorted(smoke_bearing_steps)!r} may carry "
                f"the 'smoke' marker, and no step may carry 'agy' or 'live_agy'"
            )

    live_test_sources = [
        source
        for path in (REPO_ROOT / "tests").rglob("test_*.py")
        for source in [path.read_text(encoding="utf-8")]
        if "pytest.mark.live_agy" in source
    ]
    assert live_test_sources
    assert all("pytest.mark.subprocess_e2e" in source for source in live_test_sources)


def test_test_live_agy_target_uses_live_agy_marker() -> None:
    live_body = _target_body("test-live-agy")

    assert live_body == [
        "uv run python -m ralph.verify_timeout "
        "--suite-timeout $(LIVE_AGY_SUITE_TIMEOUT_SECONDS) -- "
        'python -m pytest tests/ -q -n 1 -m "live_agy"'
    ]


def test_live_agy_suite_timeout_is_a_secondary_cap() -> None:
    makefile_text = MAKEFILE_PATH.read_text(encoding="utf-8")
    assert "LIVE_AGY_SUITE_TIMEOUT_SECONDS ?= 600" in makefile_text, (
        "Expected LIVE_AGY_SUITE_TIMEOUT_SECONDS default = 600s for the live AGY "
        "per-suite cap. The default must be at least 5x the 60s combined test "
        "budget to accommodate one full live AGY smoke run plus a PTY drain test."
    )


def test_test_verify_budget_target_runs_only_real_time_test() -> None:
    target_body = _target_body("test-verify-budget")

    assert target_body == [
        "uv run python -m ralph.verify_timeout "
        "--suite-timeout $(VERIFY_BUDGET_SUITE_TIMEOUT_SECONDS) -- "
        "python -m pytest tests/test_verify_budget_real_time.py -v"
    ], (
        "Expected the test-verify-budget target to run only "
        "tests/test_verify_budget_real_time.py under the verify_timeout "
        "wrapper with the dedicated budget-oracle per-suite cap. Drifting "
        "from this shape would either burn the 60 s per-suite cap (if "
        "more tests are added), skip the wrapper (if --suite-timeout is "
        "removed), or regress to the 60 s cap the real-time oracle "
        "cannot finish under (if VERIFY_BUDGET_SUITE_TIMEOUT_SECONDS is "
        "replaced with PYTEST_SUITE_TIMEOUT_SECONDS)."
    )

    makefile_text = MAKEFILE_PATH.read_text(encoding="utf-8")
    assert "VERIFY_BUDGET_SUITE_TIMEOUT_SECONDS ?= 270" in makefile_text, (
        "Expected a dedicated VERIFY_BUDGET_SUITE_TIMEOUT_SECONDS default "
        "of 270s for the real-time budget oracle. The oracle runs "
        "'make test' under the 225s combined hang cap, so the 60s "
        "PYTEST_SUITE_TIMEOUT_SECONDS default would SIGKILL the oracle "
        "before it can observe the budget."
    )


def test_verify_budget_real_time_test_uses_dedicated_marker(tmp_path: Path) -> None:
    target = Path(__file__).resolve().parent / "test_verify_budget_real_time.py"
    source_copy = tmp_path / "test_verify_budget_real_time.py"
    source_copy.write_text(target.read_text(encoding="utf-8"), encoding="utf-8")
    source = source_copy.read_text(encoding="utf-8")
    tree = ast.parse(source, filename="test_verify_budget_real_time.py")
    markers: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target_node in node.targets:
                if isinstance(target_node, ast.Name) and target_node.id == "pytestmark":
                    value_src = ast.unparse(node.value)
                    markers.update(
                        match.group(1) for match in re.finditer(r"pytest\.mark\.(\w+)", value_src)
                    )
    assert "subprocess_e2e" in markers, (
        "Expected the real-time budget test to keep the subprocess_e2e "
        "marker so the audit treats its subprocess.run as a real-I/O "
        "exception."
    )
    assert "verify_budget_real_time" in markers, (
        "Expected the real-time budget test to carry the dedicated "
        "verify_budget_real_time marker so the test-subprocess-e2e target "
        "excludes it from the 60 s per-suite cap."
    )


def test_makefile_exposes_explicit_twine_upload_targets() -> None:
    twine_upload_body = _target_body("twine-upload")
    twine_upload_testpypi_body = _target_body("twine-upload-testpypi")
    publish_body = _target_body("publish")
    test_pypi_body = _target_body("test-pypi")

    assert twine_upload_body == ["uv run --with twine python -m twine upload dist/*"]
    assert twine_upload_testpypi_body == [
        "uv run --with twine python -m twine upload --repository testpypi dist/*"
    ]
    assert publish_body == twine_upload_body
    assert test_pypi_body == twine_upload_testpypi_body


def test_test_auto_integrate_e2e_delegates_to_canonical_registry() -> None:
    assert _target_body("test-auto-integrate-e2e") == [
        "$(RUN_PYTHON) -m ralph.test_suites --auto-integrate-e2e"
    ]


@pytest.mark.timeout_seconds(5)
def test_every_audit_module_is_wired_into_verify_steps() -> None:
    on_disk = {path.stem for path in (REPO_ROOT / "ralph" / "testing").glob("audit_*.py")}
    wired = {
        argument.rsplit(".", 1)[-1]
        for _label, _command, args, _timeout in verify_module._VERIFY_STEPS
        for argument in args
        if argument.startswith("ralph.testing.audit_")
    }

    assert on_disk, "expected at least one audit module on disk"
    assert on_disk - wired == set(), (
        "these audit modules exist but no _VERIFY_STEPS entry runs them; "
        f"wire them into _VERIFY_STEPS or delete them: {sorted(on_disk - wired)}"
    )
    assert wired - on_disk == set(), (
        f"_VERIFY_STEPS runs audit modules that no longer exist on disk: {sorted(wired - on_disk)}"
    )


def test_the_docs_gate_never_passes_on_a_stale_cached_environment() -> None:
    match = re.search(
        r"^docs:\n((?:\t.*\n)+)", MAKEFILE_PATH.read_text(encoding="utf-8"), re.MULTILINE
    )
    assert match is not None, "Makefile has no docs target"
    recipe = match.group(1)

    assert re.search(r"\s-E\s", recipe), recipe
    assert "-W" in recipe


def test_inherited_library_docstrings_are_not_rendered() -> None:
    conf = (REPO_ROOT / "docs" / "sphinx" / "conf.py").read_text(encoding="utf-8")

    assert re.search(r"^autodoc_inherit_docstrings = False$", conf, re.MULTILINE)
