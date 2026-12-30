from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.testing import (
    audit_agent_attempt_path,
    audit_banned_constructs,
    audit_comments,
    audit_cooldown_only,
    audit_filesystem_polling_invocation,
    audit_filesystem_read_consolidation,
    audit_filesystem_write_consolidation,
    audit_fsevents_watch_consolidation,
    audit_integration_agent_path,
    audit_integration_invariants,
    audit_regression_test_elimination,
    audit_repo_structure,
    audit_test_policy,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence
    from pathlib import Path

SKIPPED_NAMES = (
    "tmp",
    "build",
    "dist",
    ".venv",
    "venv",
    "node_modules",
    "site-packages",
    "vendor",
    "__pycache__",
    "_build",
    "fixtures",
)

SEEDED_MODULE = """
import time
from pathlib import Path
from typing import Any

# regression-test-elimination: tests/test_missing.py::test_missing
# TODO: a comment that no module may keep


class First:
    pass


class Second:
    pass


def watch(observer: Any, handler: Any) -> None:
    observer.schedule(handler, ".", recursive=True)
    while True:
        time.sleep(1)


def read() -> list[Path]:
    return list(Path("x").iterdir())


def write() -> None:
    Path("x").write_text("y")


def attempt(config: Any, prompt: Any) -> None:
    from ralph.agents.invoke import invoke_agent

    invoke_agent(config, prompt)
"""

SEEDED_FILES = {
    "ralph/seeded.py": SEEDED_MODULE,
    "ralph/pipeline/conflict_resolution/seeded.py": SEEDED_MODULE,
    "ralph/agents/invoke/_workspace.py": (
        "class WorkspaceMonitor:\n"
        "    def start(self) -> None:\n"
        "        self._observer.schedule(handler, workspace_str, recursive=True)\n"
    ),
    "tests/test_seeded.py": "import time\n\n\ndef test_x() -> None:\n    time.sleep(1)\n",
    "docs/seeded.md": "An exhausted agent is benched until the run ends.\n",
    "conftest.py": "",
    "pyproject.toml": ("[tool.hatch.build.targets.sdist]\ninclude = ['/_sitecustomize_shim.py']\n"),
}


def _loaded(modules: Iterable[str]) -> list[str]:
    return [f"loaded {name}" for name in modules]


AUDITS: dict[str, Callable[[Path], Sequence[object]]] = {
    "agent_attempt_path": audit_agent_attempt_path.audit_tree,
    "banned_constructs": lambda root: audit_banned_constructs.audit_paths(["ralph"], root),
    "comments": lambda root: audit_comments.audit_paths(["ralph"], base=root),
    "cooldown_only": audit_cooldown_only.documentation_violations,
    "filesystem_polling": audit_filesystem_polling_invocation.audit_filesystem_polling_invocation,
    "filesystem_read": audit_filesystem_read_consolidation.audit_filesystem_read_consolidation,
    "filesystem_write": audit_filesystem_write_consolidation.audit_filesystem_write_consolidation,
    "fsevents": lambda root: audit_fsevents_watch_consolidation.audit_fsevents_watch_consolidation(
        root / "ralph"
    ),
    "integration_agent_path": lambda root: _loaded(audit_integration_agent_path.load_modules(root)),
    "integration_invariants": lambda root: _loaded(audit_integration_invariants.load_modules(root)),
    "regression_tests": audit_regression_test_elimination.audit_regression_test_elimination,
    "repo_structure": audit_repo_structure.collect_violations,
    "test_policy": lambda root: audit_test_policy.audit_tests_directory(root / "tests")[0],
}


def _seeded_tree(root: Path) -> Path:
    for name, text in SEEDED_FILES.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _findings(name: str, root: Path) -> list[str]:
    return sorted(str(found).replace(str(root), "") for found in AUDITS[name](root))


@pytest.mark.parametrize("name", AUDITS)
def test_the_folder_of_a_tree_does_not_change_what_is_found(name: str, tmp_path: Path) -> None:
    plain = _findings(name, _seeded_tree(tmp_path / "plain"))
    folder = tmp_path.joinpath(*SKIPPED_NAMES)

    assert any("seeded" in found for found in plain)
    assert _findings(name, _seeded_tree(folder)) == plain


@pytest.mark.parametrize("skipped", SKIPPED_NAMES)
def test_repo_structure_finds_a_violation_under_any_folder_name(
    skipped: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _seeded_tree(tmp_path / skipped / "repo")

    assert audit_repo_structure.main([str(root)], minimum_files=1) == 1
    assert "multiple top-level classes: ralph/seeded.py" in capsys.readouterr().out


def test_repo_structure_still_skips_a_temporary_folder_inside_the_tree(tmp_path: Path) -> None:
    root = _seeded_tree(tmp_path / "repo")
    kept = audit_repo_structure.collect_violations(root)
    scratch = root / "tests" / "tmp" / "scratch.py"
    scratch.parent.mkdir()
    scratch.write_text(SEEDED_MODULE, encoding="utf-8")

    assert audit_repo_structure.collect_violations(root) == kept


@pytest.mark.parametrize("emptied", ["ralph", "tests"])
def test_repo_structure_fails_when_it_found_too_few_files(
    emptied: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / f"without-{emptied}"
    for name in ("ralph", "tests"):
        (root / name).mkdir(parents=True)
        if name != emptied:
            (root / name / "module.py").write_text("VALUE = 1\n", encoding="utf-8")
    for name in ("conftest.py", "pyproject.toml"):
        (root / name).write_text(SEEDED_FILES[name], encoding="utf-8")

    assert audit_repo_structure.main([str(root)], minimum_files=1) == 2
    shown = capsys.readouterr()
    assert f"found only 0 Python files under {root / emptied}" in shown.err
    assert "OK" not in shown.out


def test_repo_structure_expects_a_whole_repository_by_default(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert audit_repo_structure.main([str(_seeded_tree(tmp_path / "repo"))]) == 2
    assert "nothing can be said about the tree" in capsys.readouterr().err


@pytest.mark.parametrize(
    "main",
    [
        audit_filesystem_polling_invocation.main,
        audit_filesystem_read_consolidation.main,
        audit_filesystem_write_consolidation.main,
        audit_regression_test_elimination.main,
    ],
    ids=["filesystem_polling", "filesystem_read", "filesystem_write", "regression_tests"],
)
def test_an_audit_that_read_no_file_does_not_report_ok(
    main: Callable[[Sequence[str]], int], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "ralph").mkdir()

    assert main([str(tmp_path)]) == 2
    shown = capsys.readouterr()
    assert "found only 0 Python files" in shown.err
    assert "OK" not in shown.out
