from __future__ import annotations

import ast
import multiprocessing
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from ralph._typed_attrs import read_attr
from ralph.process.parent_bound_pool import parent_bound_pool
from ralph.test_suites import (
    REQUIRED_AUTO_INTEGRATE_E2E_FILES,
    SANCTIONED_DEFAULT_LANE_REAL_GIT_FILES,
    find_tests_outside_every_lane,
)
from ralph.testing.policy_allowlists import (
    IO_ALLOWLIST,
    SOURCE_READ_ALLOWLIST,
    WALL_CLOCK_ALLOWLIST,
)
from ralph.testing.test_whitebox_baseline import WHITEBOX_BASELINE
from ralph.testing.whitebox_detectors import (
    analyze_module,
    canonical_patch_target,
    canonical_target_string,
    collect_whitebox_counts,
    count_private_attrs,
    count_private_imports,
    count_setattr_private,
    has_subprocess_e2e_marker,
    resolve_dotted_name,
)
from ralph.testing.whitebox_reconciliation import (
    BASELINE_DRIFT_CATEGORIES,
    WhiteboxDrift,
    reconcile_whitebox_baseline,
)

if TYPE_CHECKING:
    from collections.abc import Collection

__all__ = [
    "AuditInventory",
    "TestPolicyViolation",
    "audit_test_file",
    "audit_tests_directory",
    "audit_whitebox_ratchet",
    "collect_whitebox_counts",
    "collect_whitebox_inventory",
    "count_private_attrs",
    "count_private_imports",
    "count_setattr_private",
    "main",
    "render_whitebox_baseline",
]


def _split_names(value: str) -> set[str]:
    return set(value.split())


def _git_bound_names(tree: ast.AST) -> frozenset[str]:
    return analyze_module(tree).git_bound_names


def _is_git_crossing_root(root: str) -> bool:
    lowered = root.lower()
    return lowered in _GIT_CROSSING_ROOTS or lowered.endswith("repo")


def _is_registered_real_git_file(file_path: str) -> bool:
    try:
        relative = Path(file_path).resolve().relative_to(_PROJECT_ROOT).as_posix()
    except ValueError:
        return False
    return (
        relative in REQUIRED_AUTO_INTEGRATE_E2E_FILES
        or relative in SANCTIONED_DEFAULT_LANE_REAL_GIT_FILES
    )


_SKIP_DIRS: frozenset[str] = frozenset(
    {
        "__pycache__",
        ".venv",
        ".mypy_cache",
        ".ruff_cache",
        ".pytest_cache",
        "htmlcov",
        "build",
        "dist",
        "tmp",
    }
)

_SUBPROCESS_CALLS: frozenset[str] = frozenset(
    {
        "subprocess.run",
        "subprocess.Popen",
        "subprocess.call",
        "subprocess.check_call",
        "subprocess.check_output",
        "asyncio.create_subprocess_exec",
        "asyncio.create_subprocess_shell",
        "os.system",
        "os.popen",
    }
)
_NETWORK_CALLS: frozenset[str] = frozenset(
    {
        "socket.socket",
        "socket.create_connection",
        "urllib.request.urlopen",
        "requests.get",
        "requests.post",
        "httpx.get",
        "httpx.post",
    }
)

_SLEEP_CALLS: frozenset[str] = frozenset({"time.sleep", "asyncio.sleep"})
_WALL_CLOCK_CALLS: frozenset[str] = frozenset({"time.monotonic", "time.perf_counter"})

_ALIAS_RESOLVED_CALLS: frozenset[str] = (
    _SLEEP_CALLS | _WALL_CLOCK_CALLS | _SUBPROCESS_CALLS | _NETWORK_CALLS
)

_GIT_CROSSING_ROOTS: frozenset[str] = frozenset({"repo", "git"})

_SUBPROCESS_E2E_FILES: set[str] = set()

_SLEEP_ALLOWLIST: set[str] = {"descendant_hang"}

_IO_ALLOWLIST = IO_ALLOWLIST

_SOURCE_READ_ALLOWLIST = SOURCE_READ_ALLOWLIST

_PATH_READ_METHODS: frozenset[str] = frozenset({"read_text", "read_bytes"})

_WALL_CLOCK_ALLOWLIST = WALL_CLOCK_ALLOWLIST

_SMOKE_NAME_ALLOWLIST: set[str] = {
    "test_smoke_capability_breaks_when_supported_but_unrendered",
    "test_exec_smoke_subprocess_e2e",
    "test_cli_smoke",
    "test_cli_smoke_headless_claude",
    "test_kimi_smoke_harness",
    "test_planning_cross_model_smoke",
    "test_smoke_agy_end_to_end",
    "test_smoke_agy_full_lifecycle_e2e",
    "test_smoke_canonical_path",
    "test_smoke_ccs",
    "test_smoke_plumbing_uses_canonical_submit",
}

_PATH_IO_METHODS: frozenset[str] = frozenset(
    {"read_text", "write_text", "read_bytes", "write_bytes", "open"}
)
_PATH_IO_CALLS: frozenset[str] = frozenset(f"Path.{method}" for method in _PATH_IO_METHODS)

_MONKEYPATCH_PATTERNS: set[str] = _split_names(
    """
    monkeypatch.setattr monkeypatch.setenv monkeypatch.delenv monkeypatch.setitem
    monkeypatch.delitem unittest.mock.patch mock.patch mocker.patch patch(
    """
)

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_WHITEBOX_CATEGORIES: tuple[str, ...] = (
    "setattr_private",
    "private_import",
    "private_attr",
)
WhiteboxCounts = dict[str, int]
WhiteboxBaseline = Mapping[str, Mapping[str, int]]
_AUDIT_FORK_CONTEXT = multiprocessing.get_context("fork")
_AUDIT_WORKER_CAP = 8
_AUDIT_PARALLEL_THRESHOLD = 64


class _WorkerState:
    __slots__ = ("baseline", "e2e_stems")

    def __init__(self) -> None:
        self.baseline: WhiteboxBaseline = {}
        self.e2e_stems: frozenset[str] = frozenset()


_WORKER_STATE = _WorkerState()


class TestPolicyViolation:
    __slots__ = ("category", "detail", "file_path", "line")
    __test__ = False

    def __init__(
        self,
        file_path: str,
        line: int,
        category: str,
        detail: str,
    ) -> None:
        self.file_path = file_path
        self.line = line
        self.category = category
        self.detail = detail

    def __str__(self) -> str:
        return f"{self.file_path}:{self.line}: [{self.category}] {self.detail}"


@dataclass
class AuditInventory:
    counts: dict[str, WhiteboxCounts] = field(default_factory=dict)

    existing_paths: set[str] = field(default_factory=set)

    module_markers: set[str] = field(default_factory=set)


class TestPolicyAuditor:
    __slots__ = (
        "_git_roots",
        "_is_subprocess_e2e",
        "_skip_git",
        "_skip_io",
        "_skip_sleep",
        "_skip_subprocess_network",
        "_skip_wall_clock",
        "_source_read_exempt",
        "_uses_tmp_path",
        "facts",
        "file_path",
        "source_lines",
        "violations",
    )

    def __init__(
        self,
        file_path: str,
        source: str,
        tree: ast.AST | None = None,
        *,
        monkeypatch_patterns: Collection[str] | None = None,
        subprocess_e2e_stems: Collection[str] | None = None,
    ) -> None:
        self.file_path = file_path
        self.source_lines = source.splitlines()
        self.violations: list[TestPolicyViolation] = []
        stem = Path(file_path).stem
        self._source_read_exempt = stem in _SOURCE_READ_ALLOWLIST
        parsed_tree = tree if tree is not None else ast.parse(source, filename=file_path)
        patterns = _MONKEYPATCH_PATTERNS if monkeypatch_patterns is None else monkeypatch_patterns
        self.facts = analyze_module(parsed_tree, monkeypatch_patterns=patterns)
        e2e_stems = _SUBPROCESS_E2E_FILES if subprocess_e2e_stems is None else subprocess_e2e_stems
        self._is_subprocess_e2e = stem in e2e_stems or self.facts.has_subprocess_e2e_marker
        self._skip_sleep = stem in _SLEEP_ALLOWLIST or self._is_subprocess_e2e
        self._skip_io = stem in _IO_ALLOWLIST or self._is_subprocess_e2e
        self._skip_wall_clock = stem in _WALL_CLOCK_ALLOWLIST or self._is_subprocess_e2e
        self._skip_subprocess_network = self._is_subprocess_e2e
        self._skip_git = self._is_subprocess_e2e or _is_registered_real_git_file(file_path)
        if not self._skip_git and "git" in source:
            self._git_roots = self.facts.git_bound_names
        else:
            self._git_roots = frozenset()
        self._uses_tmp_path = "tmp_path" in source
        self._check_calls()

    def _add_violation(self, node: ast.AST, category: str, detail: str) -> None:
        lineno: int = read_attr(node, "lineno", 0)
        self.violations.append(
            TestPolicyViolation(
                file_path=self.file_path,
                line=lineno,
                category=category,
                detail=detail,
            )
        )

    def _check_calls(self) -> None:
        for node, written_name, inside_wait_for in self.facts.call_sites:
            func_name = self._resolve_call_name(written_name)
            self._check_sleep_call(node, func_name)
            self._check_io_call(node, func_name)
            self._check_git_call(node, func_name)
            self._check_wall_clock_call(node, func_name)
            self._check_blocking_wait_call(node, func_name, inside_wait_for=inside_wait_for)

    def _resolve_call_name(self, written_name: str | None) -> str | None:
        if written_name is None:
            return None
        if written_name in _ALIAS_RESOLVED_CALLS:
            return written_name
        aliases = self.facts.import_aliases
        if not aliases:
            return written_name
        root = written_name.split(".", 1)[0]
        if root not in aliases:
            return written_name
        for candidate in sorted(resolve_dotted_name(written_name, aliases)):
            if candidate in _ALIAS_RESOLVED_CALLS:
                return candidate
        return written_name

    def _check_sleep_call(self, node: ast.Call, func_name: str | None) -> None:
        if func_name is None:
            return
        if func_name not in _SLEEP_CALLS:
            return
        if self._skip_sleep:
            return
        if self._is_target_patched(func_name):
            return

        if node.args:
            first_arg = node.args[0]
            if isinstance(first_arg, ast.Constant):
                if isinstance(first_arg.value, int | float) and first_arg.value <= 0:
                    return
                if isinstance(first_arg.value, int | float) and first_arg.value > 0:
                    self._add_violation(
                        node,
                        "sleep",
                        f"{func_name}({first_arg.value}) — "
                        "sleep with positive argument is a design defect",
                    )
                    return
            self._add_violation(
                node,
                "sleep",
                f"{func_name}(...) — dynamic sleep call; inject a clock abstraction instead",
            )

    def _check_io_call(self, node: ast.Call, func_name: str | None) -> None:
        if self._skip_io:
            return
        if func_name is None:
            self._check_anonymous_path_io_call(node)
        elif func_name == "open":
            if not self._is_target_patched("builtins.open"):
                self._add_violation(
                    node,
                    "io",
                    "open() — real file I/O in test; use MemoryWorkspace, tmp_path, or monkeypatch",
                )
        elif func_name in _PATH_IO_CALLS:
            method_name = func_name.split(".", 1)[1]
            if self._is_source_read_exempt(method_name):
                return
            target = canonical_patch_target("Path", method_name)
            if not self._is_target_patched(target) and not self._uses_tmp_path:
                self._add_violation(
                    node,
                    "io",
                    f"{func_name}() — real filesystem I/O in test; use tmp_path fixture",
                )
        elif func_name in _SUBPROCESS_CALLS:
            if not self._skip_subprocess_network:
                self._add_violation(
                    node,
                    "io",
                    f"{func_name}() — subprocess call in test; use MockProcessExecutor",
                )
        elif func_name in _NETWORK_CALLS and not (
            self._skip_subprocess_network or self._is_target_patched(func_name)
        ):
            self._add_violation(
                node,
                "io",
                f"{func_name}() — network I/O in test; use mock/patch at the boundary",
            )

    def _check_git_call(self, node: ast.Call, func_name: str | None) -> None:
        if self._skip_git or func_name is None:
            return
        root = func_name.split(".", 1)[0]
        if root not in self._git_roots:
            return
        if not _is_git_crossing_root(root):
            return
        self._add_violation(
            node,
            "io",
            f"{func_name}() — real Git boundary crossing in test; "
            "mark the file subprocess_e2e or route repository setup "
            "through the simulated Git seam",
        )

    def _is_source_read_exempt(self, method_name: str) -> bool:
        return self._source_read_exempt and method_name in _PATH_READ_METHODS

    def _check_anonymous_path_io_call(self, node: ast.Call) -> None:
        if not (isinstance(node.func, ast.Attribute) and node.func.attr in _PATH_IO_METHODS):
            return
        if self._is_source_read_exempt(node.func.attr):
            return
        target = canonical_patch_target("Path", node.func.attr)
        if self._is_target_patched(target) or self._uses_tmp_path:
            return
        self._add_violation(
            node,
            "io",
            f".{node.func.attr}() — real filesystem I/O in test; use tmp_path fixture",
        )

    def _check_wall_clock_call(self, node: ast.Call, func_name: str | None) -> None:
        if func_name is None:
            return
        if func_name in _WALL_CLOCK_CALLS:
            if self._skip_wall_clock or self._is_target_patched(func_name):
                return
            self._add_violation(
                node,
                "wall-clock",
                f"{func_name}() - real wall-clock measurement in test; "
                "inject a clock abstraction instead",
            )

    def _check_blocking_wait_call(
        self,
        node: ast.Call,
        func_name: str | None,
        *,
        inside_wait_for: bool,
    ) -> None:
        if func_name is None:
            return
        if func_name.endswith(".wait") and not node.args and not node.keywords:
            if inside_wait_for:
                return
            if self._is_subprocess_e2e:
                return
            self._add_violation(
                node,
                "blocking-wait",
                f"{func_name}() without timeout - blocking wait in test; always specify a timeout",
            )

    def _is_target_patched(self, target: str) -> bool:
        canonical = canonical_target_string(target)
        return canonical in self.facts.patched_targets


def _collect_subprocess_e2e_files(tests_root: Path) -> set[str]:
    e2e_files: set[str] = set()
    for py_file in tests_root.rglob("*.py"):
        if any(part in _SKIP_DIRS for part in py_file.relative_to(tests_root).parts):
            continue
        try:
            content = py_file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if "subprocess_e2e" not in content:
            continue
        try:
            tree = ast.parse(content, filename=str(py_file))
        except SyntaxError:
            e2e_files.add(py_file.stem)
            continue
        if has_subprocess_e2e_marker(tree):
            e2e_files.add(py_file.stem)
    return e2e_files


def _iter_test_files(tests_root: Path) -> list[Path]:
    return [
        path
        for path in sorted(tests_root.rglob("*.py"))
        if not any(part in _SKIP_DIRS for part in path.relative_to(tests_root).parts)
    ]


def _baseline_key(file_path: Path, tests_root: Path | None = None) -> str:
    try:
        return file_path.relative_to(_PROJECT_ROOT).as_posix()
    except ValueError:
        pass

    if tests_root is not None:
        try:
            relative = file_path.relative_to(tests_root)
            return (Path("tests") / relative).as_posix()
        except ValueError:
            pass

    resolved = file_path.resolve()
    try:
        return resolved.relative_to(_PROJECT_ROOT).as_posix()
    except ValueError:
        pass

    if tests_root is not None:
        try:
            relative = resolved.relative_to(tests_root.resolve())
        except ValueError:
            relative = Path(file_path.name)
        return (Path("tests") / relative).as_posix()
    return (Path("tests") / file_path.name).as_posix()


def collect_whitebox_inventory(tests_root: Path) -> dict[str, WhiteboxCounts]:
    inventory: dict[str, WhiteboxCounts] = {}
    for path in _iter_test_files(tests_root):
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(path))
        except (OSError, UnicodeDecodeError, SyntaxError):
            continue
        counts = collect_whitebox_counts(tree)
        if any(count > 0 for count in counts.values()):
            inventory[_baseline_key(path, tests_root)] = counts
    return inventory


def render_whitebox_baseline(inventory: Mapping[str, Mapping[str, int]]) -> str:
    lines = [
        "from __future__ import annotations",
        "",
        "INIT_COMPLETE = True",
        "",
        '_RAW = """',
    ]
    for path in sorted(inventory):
        counts = inventory[path]
        if not any(counts.get(category, 0) > 0 for category in _WHITEBOX_CATEGORIES):
            continue
        lines.append(
            f"{path}|{counts.get('setattr_private', 0)},"
            f"{counts.get('private_import', 0)},{counts.get('private_attr', 0)}"
        )
    lines.extend(
        [
            '"""',
            "",
            "",
            "def _parse(raw: str) -> dict[str, dict[str, int]]:",
            "    table: dict[str, dict[str, int]] = {}",
            "    for line in raw.splitlines():",
            "        record = line.strip()",
            "        if not record:",
            "            continue",
            '        path, counts = record.split("|")',
            '        setattr_private, private_import, private_attr = counts.split(",")',
            "        table[path] = {",
            '            "setattr_private": int(setattr_private),',
            '            "private_import": int(private_import),',
            '            "private_attr": int(private_attr),',
            "        }",
            "    return table",
            "",
            "",
            "WHITEBOX_BASELINE: dict[str, dict[str, int]] = _parse(_RAW)",
        ]
    )
    return "\n".join(lines) + "\n"


def audit_whitebox_ratchet(
    file_path: Path,
    counts: Mapping[str, int],
    baseline: WhiteboxBaseline,
    baseline_key: str | None = None,
) -> list[TestPolicyViolation]:
    if not any(count > 0 for count in counts.values()):
        return []
    key = baseline_key or _baseline_key(file_path)
    ceiling = baseline.get(key)
    if ceiling is None:
        return [
            TestPolicyViolation(
                file_path=str(file_path),
                line=1,
                category="whitebox-baseline-missing",
                detail=(
                    "white-box usage is absent from the frozen baseline; "
                    f"current counts: {dict(counts)}"
                ),
            )
        ]

    violations: list[TestPolicyViolation] = []
    for category in _WHITEBOX_CATEGORIES:
        current = counts.get(category, 0)
        allowed = ceiling.get(category, 0)
        if current > allowed:
            violations.append(
                TestPolicyViolation(
                    file_path=str(file_path),
                    line=1,
                    category="whitebox-regression",
                    detail=(f"{category} count {current} exceeds frozen ceiling {allowed}"),
                )
            )
    return violations


def audit_test_file(
    file_path: Path,
    *,
    baseline: WhiteboxBaseline | None = None,
    baseline_key: str | None = None,
    inventory: AuditInventory | None = None,
    subprocess_e2e_stems: Collection[str] | None = None,
) -> list[TestPolicyViolation]:
    if not file_path.is_file() or file_path.suffix != ".py":
        return []
    key = baseline_key or _baseline_key(file_path)
    if inventory is not None:
        inventory.existing_paths.add(key)
        inventory.module_markers = set()
    try:
        source = file_path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(file_path))
    except (OSError, UnicodeDecodeError, SyntaxError):
        return []

    auditor = TestPolicyAuditor(
        str(file_path),
        source,
        tree,
        subprocess_e2e_stems=subprocess_e2e_stems,
    )
    effective_baseline = WHITEBOX_BASELINE if baseline is None else baseline
    auditor.violations.extend(
        audit_whitebox_ratchet(
            file_path,
            auditor.facts.counts,
            effective_baseline,
            baseline_key,
        )
    )
    if inventory is not None:
        inventory.module_markers = set(auditor.facts.markers)
        if any(count > 0 for count in auditor.facts.counts.values()):
            inventory.counts[key] = dict(auditor.facts.counts)
    return auditor.violations


def _init_audit_worker(
    e2e_stems: frozenset[str],
    baseline: WhiteboxBaseline,
) -> None:
    _WORKER_STATE.baseline = baseline
    _WORKER_STATE.e2e_stems = e2e_stems


def _audit_file_task(
    task: tuple[str, str],
) -> tuple[list[tuple[int, str, str]], frozenset[str], dict[str, int]]:
    file_path_str, baseline_key = task
    path = Path(file_path_str)
    inventory = AuditInventory()
    violations = audit_test_file(
        path,
        baseline=_WORKER_STATE.baseline,
        baseline_key=baseline_key,
        inventory=inventory,
        subprocess_e2e_stems=_WORKER_STATE.e2e_stems,
    )
    return (
        [(violation.line, violation.category, violation.detail) for violation in violations],
        frozenset(inventory.module_markers),
        dict(inventory.counts.get(baseline_key, {})),
    )


def _audit_files(
    work: Sequence[tuple[Path, str]],
    e2e_stems: frozenset[str],
    baseline: WhiteboxBaseline,
) -> list[tuple[list[tuple[int, str, str]], frozenset[str], dict[str, int]]]:
    if not work:
        return []
    tasks = [(str(path), key) for path, key in work]
    if len(tasks) < _AUDIT_PARALLEL_THRESHOLD:
        _init_audit_worker(e2e_stems, baseline)
        return [_audit_file_task(task) for task in tasks]
    workers = min(_AUDIT_WORKER_CAP, os.cpu_count() or 1, len(tasks))
    with parent_bound_pool(
        workers,
        mp_context=_AUDIT_FORK_CONTEXT,
        initializer=partial(_init_audit_worker, e2e_stems, baseline),
    ) as pool:
        return list(pool.map(_audit_file_task, tasks, chunksize=32))


def audit_tests_directory(
    tests_root: Path,
    *,
    baseline: WhiteboxBaseline | None = None,
    inventory: AuditInventory | None = None,
) -> tuple[list[TestPolicyViolation], int]:
    _SUBPROCESS_E2E_FILES.clear()
    _SUBPROCESS_E2E_FILES.update(_collect_subprocess_e2e_files(tests_root))

    collector = AuditInventory() if inventory is None else inventory
    all_violations: list[TestPolicyViolation] = []
    files_checked = 0

    work: list[tuple[Path, str]] = []
    for py_file in _iter_test_files(tests_root):
        if py_file.name in ("test_process_audit.py", "audit_test_policy.py"):
            collector.existing_paths.add(_baseline_key(py_file, tests_root))
            continue
        if "fixtures" in py_file.relative_to(tests_root).parts:
            collector.existing_paths.add(_baseline_key(py_file, tests_root))
            continue
        work.append((py_file, _baseline_key(py_file, tests_root)))

    e2e_stems = frozenset(_SUBPROCESS_E2E_FILES)
    effective_baseline = WHITEBOX_BASELINE if baseline is None else baseline
    results = _audit_files(work, e2e_stems, effective_baseline)
    for (py_file, key), (raw_violations, markers, counts) in zip(work, results, strict=True):
        collector.existing_paths.add(key)
        collector.module_markers = set(markers)
        if any(count > 0 for count in counts.values()):
            collector.counts[key] = counts
        for line, category, detail in raw_violations:
            all_violations.append(
                TestPolicyViolation(
                    file_path=str(py_file),
                    line=line,
                    category=category,
                    detail=detail,
                )
            )
        if (
            "smoke" in py_file.stem.lower()
            and py_file.stem not in _SMOKE_NAME_ALLOWLIST
            and "smoke" not in collector.module_markers
        ):
            all_violations.append(
                TestPolicyViolation(
                    file_path=str(py_file),
                    line=1,
                    category="smoke-unmarked",
                    detail=(
                        f"Test file '{py_file.name}' has 'smoke' in the name "
                        f"but is not marked with @pytest.mark.smoke. Without "
                        f"the marker, pytest's -m 'not smoke' addopts will "
                        f"NOT exclude it and it will leak into the regular "
                        f"test suite. Mark it: 'pytestmark = pytest.mark.smoke' "
                        f"or '@pytest.mark.smoke' on each test, and name the file "
                        f"in make test-verification-smoke. If it belongs in the "
                        f"regular suite, add it to _SMOKE_NAME_ALLOWLIST."
                    ),
                )
            )
        files_checked += 1

    if tests_root.name == "tests":
        all_violations.extend(
            TestPolicyViolation(
                file_path=str(tests_root.parent / path),
                line=1,
                category="no-lane",
                detail=reason,
            )
            for path, reason in find_tests_outside_every_lane(tests_root.parent)
        )

    return all_violations, files_checked


def _describes_baseline_tree(tests_root: Path) -> bool:
    return tests_root.resolve() == (_PROJECT_ROOT / "tests").resolve()


def reconcile_baseline(
    tests_root: Path,
    inventory: AuditInventory,
    baseline: WhiteboxBaseline,
) -> list[WhiteboxDrift]:
    if not _describes_baseline_tree(tests_root):
        return []
    drifts = reconcile_whitebox_baseline(
        inventory.counts,
        baseline,
        existing_paths=inventory.existing_paths,
    )
    return [drift for drift in drifts if drift.category in BASELINE_DRIFT_CATEGORIES]


def main(
    argv: list[str] | None = None,
    *,
    baseline: WhiteboxBaseline | None = None,
) -> int:
    args = argv if argv is not None else sys.argv[1:]
    emit_baseline = "--emit-baseline" in args
    positional = [argument for argument in args if argument != "--emit-baseline"]
    if len(positional) > 1 or any(argument.startswith("-") for argument in positional):
        sys.stderr.write(
            "Usage: python -m ralph.testing.audit_test_policy [--emit-baseline] [tests_root]\n"
        )
        return 2

    tests_root = Path(positional[0]) if positional else (_PROJECT_ROOT / "tests")

    if not tests_root.is_dir():
        sys.stderr.write(f"Error: tests directory not found: {tests_root}\n")
        return 2

    if emit_baseline:
        inventory = collect_whitebox_inventory(tests_root)
        sys.stdout.write(render_whitebox_baseline(inventory))
        return 0

    effective_baseline = WHITEBOX_BASELINE if baseline is None else baseline
    collector = AuditInventory()
    violations, files_checked = audit_tests_directory(
        tests_root,
        baseline=effective_baseline,
        inventory=collector,
    )
    drifts = reconcile_baseline(tests_root, collector, effective_baseline)
    sys.stdout.write(f"Auditing test files in: {tests_root}\n")
    sys.stdout.write(f"Subprocess/network E2E files exempt: {len(_SUBPROCESS_E2E_FILES)}\n")
    sys.stdout.write("\n")

    if violations:
        sys.stdout.write(
            f"POLICY VIOLATIONS FOUND: {len(violations)} violation(s) in {files_checked} file(s)\n"
        )
        sys.stdout.write(str("=" * 72) + "\n")
        for violation in violations:
            sys.stdout.write(f"  {violation}\n")
        sys.stdout.write("\n")
        sys.stdout.write("These violations are test design defects. Fix the test, not the audit.\n")
        sys.stdout.write("Guidance: docs/agents/testing-guide.md §'Test Performance Policy'\n")

    if drifts:
        sys.stdout.write(
            f"WHITE-BOX BASELINE DRIFT: {len(drifts)} row(s) disagree with the frozen baseline\n"
        )
        sys.stdout.write(str("=" * 72) + "\n")
        for drift in drifts:
            sys.stdout.write(f"  {drift.path}: [{drift.category}] {drift.detail}\n")
        sys.stdout.write("\n")
        sys.stdout.write("Fix the FROZEN BASELINE, not the audit:\n")
        sys.stdout.write("  python -m ralph.testing.audit_test_policy --emit-baseline\n")
        sys.stdout.write("lowers the ceiling to the current count; update the matching ledger\n")
        sys.stdout.write("row in docs/agents/testing-guide.md in the SAME edit, because a\n")
        sys.stdout.write("lowered ceiling without a matching ledger row leaves the ledger\n")
        sys.stdout.write("claiming coupling the tree no longer has.\n")

    if violations or drifts:
        return 1

    sys.stdout.write(f"No policy violations found in {files_checked} file(s).\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
