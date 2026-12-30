from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ralph.testing import (
    audit_activity_aware_watchdog,
    audit_agent_attempt_path,
    audit_agent_failure_single_owner,
    audit_agent_module_state,
    audit_agent_registry_sync,
    audit_artifact_submission_canonical_path,
    audit_banned_constructs,
    audit_cast_policy,
    audit_comments,
    audit_cooldown_only,
    audit_dependency_integrity,
    audit_di_seam,
    audit_filesystem_polling_invocation,
    audit_filesystem_read_consolidation,
    audit_filesystem_write_consolidation,
    audit_import_order,
    audit_instruction_integrity,
    audit_integration_agent_path,
    audit_integration_invariants,
    audit_integration_no_legacy,
    audit_integration_single_source,
    audit_integration_swallow,
    audit_kwargs_forwarding,
    audit_lint_bypass,
    audit_mcp_timeout,
    audit_opts_key_drift,
    audit_regression_test_elimination,
    audit_repo_structure,
    audit_resource_lifecycle,
    audit_sast,
    audit_secret_scan,
    audit_test_integrity,
    audit_test_policy,
    audit_typecheck_bypass,
    audit_watchdog_drift,
)

if TYPE_CHECKING:
    from collections.abc import Callable

AUDIT_MODULES = Path(audit_repo_structure.__file__).parent

AUDITS: dict[str, Callable[[Path], object]] = {
    "activity_aware_watchdog": audit_activity_aware_watchdog.audit_activity_aware_watchdog,
    "agent_attempt_path": audit_agent_attempt_path.audit_tree,
    "agent_failure_single_owner": audit_agent_failure_single_owner.audit_single_owner,
    "agent_module_state": audit_agent_module_state.run_audit,
    "agent_registry_sync": audit_agent_registry_sync.run_audit,
    "artifact_submission": audit_artifact_submission_canonical_path.audit,
    "banned_constructs": lambda root: audit_banned_constructs.audit_paths([str(root / "ralph")]),
    "cast_policy": audit_cast_policy.audit_codebase,
    "comments": audit_comments.audit_repository,
    "cooldown_only": audit_cooldown_only.documentation_violations,
    "dependency_integrity": lambda root: audit_dependency_integrity.audit_dependency_roots(
        root, root
    ),
    "di_seam": lambda root: audit_di_seam.audit_pass1(root, ("ralph",)),
    "filesystem_polling": audit_filesystem_polling_invocation.audit_filesystem_polling_invocation,
    "filesystem_read": audit_filesystem_read_consolidation.audit_filesystem_read_consolidation,
    "filesystem_write": audit_filesystem_write_consolidation.audit_filesystem_write_consolidation,
    "import_order": audit_import_order.audit_tree,
    "instruction_integrity": audit_instruction_integrity.audit_instruction_integrity,
    "integration_agent_path": audit_integration_agent_path.load_modules,
    "integration_invariants": audit_integration_invariants.load_modules,
    "integration_no_legacy": audit_integration_no_legacy.audit_tree,
    "integration_single_source": audit_integration_single_source.audit_tree,
    "integration_swallow": audit_integration_swallow.audit_tree,
    "kwargs_forwarding": audit_kwargs_forwarding.audit_tree,
    "lint_bypass": audit_lint_bypass.audit_codebase,
    "mcp_timeout": audit_mcp_timeout.audit_mcp_directory,
    "opts_key_drift": audit_opts_key_drift.audit_tree,
    "regression_tests": audit_regression_test_elimination.audit_regression_test_elimination,
    "repo_structure": audit_repo_structure.collect_violations,
    "resource_lifecycle": audit_resource_lifecycle.audit_resource_lifecycle_directory,
    "sast": lambda root: audit_sast.audit_sast_roots(None, root),
    "secret_scan": lambda root: audit_secret_scan.audit_secret_roots(root, root),
    "test_integrity": audit_test_integrity.audit_pytest_detection,
    "test_policy": audit_test_policy.audit_tests_directory,
    "typecheck_bypass": audit_typecheck_bypass.audit_codebase,
    "watchdog_drift": audit_watchdog_drift.audit_watchdog_drift,
}


def _empty_tree(root: Path) -> Path:
    for name in ("ralph/agents", "ralph/pipeline", "tests"):
        (root / name).mkdir(parents=True)
    return root


@pytest.mark.parametrize("name", AUDITS)
def test_an_audit_that_found_no_file_stops_with_an_error(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit, match="found only 0 files to audit under"):
        AUDITS[name](_empty_tree(tmp_path / "tree"))


def test_agent_module_state_checks_the_agent_modules_of_this_repository(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert audit_agent_module_state.main() == 0
    assert "Audit: OK" in capsys.readouterr().out


def test_repo_structure_expects_a_whole_repository(tmp_path: Path) -> None:
    root = _empty_tree(tmp_path / "tree")
    (root / "ralph" / "module.py").write_text("VALUE = 1\n", encoding="utf-8")

    with pytest.raises(SystemExit, match=r"found only 1 files .*/ralph \(expected at least 1000\)"):
        audit_repo_structure.main([str(root)])


def test_every_audit_that_lists_a_tree_uses_the_shared_check() -> None:
    lists_files = re.compile(r"\.(rglob|walk_files|glob)\(|os\.walk\(")
    unchecked = [
        path.name
        for path in sorted(AUDIT_MODULES.glob("audit_*.py"))
        if lists_files.search(source := path.read_text(encoding="utf-8"))
        and "ralph.testing._audit_scan_scope import" not in source
    ]
    assert unchecked == ["audit_artifact_skill_types.py"]
