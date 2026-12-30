from __future__ import annotations

import io
import sys
import tokenize
import tomllib
from dataclasses import dataclass
from pathlib import Path

from ralph.testing._audit_scan_scope import python_files, report_too_few_files
from ralph.testing._repo_structure_allowlists import (
    _LEGACY_LARGE_FILE_ALLOWLIST,
    _LEGACY_MULTIPLE_CLASS_ALLOWLIST,
    _LEGACY_PRIVATE_IMPORT_ALLOWLIST,
    _MAX_FILE_LINES,
)
from ralph.testing.repo_structure_boundary_rules import collect_boundary_violations
from ralph.testing.repo_structure_git_plumbing import collect_git_plumbing_violations

REPO_ROOT = Path(__file__).resolve().parents[2]
_SCANNED_DIRS = ("ralph", "tests")
_MIN_FILES_PER_SCANNED_DIR = 1_000
_REPO_ROOT_STANDALONE_FILES = ("conftest.py",)
_SKIP_DIRS = frozenset({"__pycache__", ".venv", "tmp"})
_TYPE_IGNORE_MARKER = "# type:" + " ignore"
_NOQA_MARKER = "# no" + "qa"
_PYPROJECT_NAME = "pyproject.toml"
_SDIST_ROOT_SHIM_ENTRY = "/_sitecustomize_shim.py"


@dataclass(frozen=True)
class _Analysis:
    line_count: int
    top_level_classes: tuple[str, ...]
    nested_classes: tuple[tuple[int, str, str], ...]
    bypass_comments: tuple[tuple[int, str], ...]
    private_ralph_imports: tuple[tuple[str, list[str]], ...]


_PY_FILE_CACHE: dict[Path, tuple[Path, ...]] = {}
_SOURCE_CACHE: dict[Path, str] = {}
_ANALYSIS_CACHE: dict[Path, _Analysis] = {}


def _all_py_files(base: Path) -> tuple[Path, ...]:
    cached = _PY_FILE_CACHE.get(base)
    if cached is None:
        cached = python_files(base, _SKIP_DIRS)
        _PY_FILE_CACHE[base] = cached
    return cached


def _read_path(path: Path) -> str:
    cached = _SOURCE_CACHE.get(path)
    if cached is None:
        cached = path.read_text(encoding="utf-8")
        _SOURCE_CACHE[path] = cached
    return cached


def _scan_private_imports(lines: tuple[str, ...]) -> tuple[tuple[str, list[str]], ...]:
    results: list[tuple[str, list[str]]] = []
    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped.startswith("from ralph") or " import " not in stripped:
            continue
        module_part, imported_part = stripped.split(" import ", 1)
        module = module_part[len("from ") :].strip()
        if not module.startswith("ralph"):
            continue
        private_names = []
        for item in imported_part.split(","):
            name = item.split("#", 1)[0].strip()
            if not name:
                continue
            if " as " in name:
                name = name.split(" as ", 1)[0].strip()
            if name.startswith("_"):
                private_names.append(name)
        if private_names:
            results.append((module, private_names))
    return tuple(results)


def _record_bypass_comment(
    *,
    tok_string: str,
    start_row: int,
    lines: tuple[str, ...],
    bypass_comments: list[tuple[int, str]],
) -> None:
    if _TYPE_IGNORE_MARKER not in tok_string and _NOQA_MARKER not in tok_string:
        return
    line = lines[start_row - 1].rstrip() if start_row - 1 < len(lines) else ""
    bypass_comments.append((start_row, line))


def _scan_structure(
    src: str, lines: tuple[str, ...]
) -> tuple[tuple[str, ...], tuple[tuple[int, str, str], ...], tuple[tuple[int, str], ...]]:
    has_class = "class " in src or "class\t" in src or "class\n" in src or "class(" in src
    has_bypass = _TYPE_IGNORE_MARKER in src or _NOQA_MARKER in src
    if not has_class and not has_bypass:
        return (), (), ()

    top_level_classes: list[str] = []
    nested_classes: list[tuple[int, str, str]] = []
    bypass_comments: list[tuple[int, str]] = []
    indent_level = 0
    class_stack: list[tuple[str, int]] = []
    pending_class_name: str | None = None
    pending_top_level = False
    pending_nested_outer: str | None = None

    try:
        tokens = tokenize.generate_tokens(io.StringIO(src).readline)
        for tok_type, tok_string, (start_row, _), *_rest in tokens:
            if tok_type == tokenize.INDENT:
                indent_level += 1
                if pending_class_name is not None:
                    class_stack.append((pending_class_name, indent_level))
                    pending_class_name = None
                continue
            if tok_type == tokenize.DEDENT:
                indent_level = max(0, indent_level - 1)
                while class_stack and class_stack[-1][1] > indent_level:
                    class_stack.pop()
                continue
            if tok_type == tokenize.COMMENT:
                if has_bypass:
                    _record_bypass_comment(
                        tok_string=tok_string,
                        start_row=start_row,
                        lines=lines,
                        bypass_comments=bypass_comments,
                    )
                continue
            if tok_type == tokenize.NAME and tok_string == "class":
                pending_class_name = None
                pending_top_level = indent_level == 0
                pending_nested_outer = class_stack[-1][0] if class_stack else None
                continue
            if (
                pending_top_level or pending_nested_outer is not None
            ) and tok_type == tokenize.NAME:
                if pending_top_level and not tok_string.startswith("_"):
                    top_level_classes.append(tok_string)
                if pending_nested_outer is not None and indent_level > 0:
                    nested_classes.append((start_row, pending_nested_outer, tok_string))
                pending_class_name = tok_string
                pending_top_level = False
                pending_nested_outer = None
                continue
            if (pending_top_level or pending_nested_outer is not None) and tok_type not in {
                tokenize.NL,
                tokenize.NEWLINE,
                tokenize.COMMENT,
            }:
                pending_top_level = False
                pending_nested_outer = None
    except tokenize.TokenError:
        return (), (), ()

    return tuple(top_level_classes), tuple(nested_classes), tuple(bypass_comments)


def _analysis(path: Path) -> _Analysis:
    cached = _ANALYSIS_CACHE.get(path)
    if cached is None:
        src = _read_path(path)
        lines = tuple(src.splitlines())
        top_level_classes, nested_classes, bypass_comments = _scan_structure(src, lines)
        cached = _Analysis(
            line_count=len(lines),
            top_level_classes=top_level_classes,
            nested_classes=nested_classes,
            bypass_comments=bypass_comments,
            private_ralph_imports=_scan_private_imports(lines),
        )
        _ANALYSIS_CACHE[path] = cached
    return cached


def _collect_source_violations(repo_root: Path) -> list[str]:
    violations: list[str] = []
    for name in _SCANNED_DIRS:
        for path in _all_py_files(repo_root / name):
            rel = str(path.relative_to(repo_root))
            data = _analysis(path)
            line_count = data.line_count
            if rel not in _LEGACY_LARGE_FILE_ALLOWLIST and line_count > _MAX_FILE_LINES:
                violations.append(f"file too large: {line_count} lines: {rel}")
            classes = list(data.top_level_classes)
            if len(classes) > 1 and rel not in _LEGACY_MULTIPLE_CLASS_ALLOWLIST:
                violations.append(f"multiple top-level classes: {rel}: {classes[:5]}")
            for module, names in data.private_ralph_imports:
                if name != "tests":
                    continue
                key = (rel, module, tuple(names))
                if key in _LEGACY_PRIVATE_IMPORT_ALLOWLIST:
                    continue
                violations.append(f"private ralph import: {rel}: from {module} import {names}")
            for lineno, line in data.bypass_comments:
                violations.append(f"bypass comment: {rel}:{lineno}: {line}")
            if name == "ralph":
                for lineno, outer, inner in data.nested_classes:
                    violations.append(f"nested class: {rel}:{lineno}: {outer}.{inner}")
    return violations


def _collect_repo_root_violations(repo_root: Path) -> list[str]:
    violations: list[str] = []
    for rel in _REPO_ROOT_STANDALONE_FILES:
        path = repo_root / rel
        if not path.exists():
            violations.append(f"expected file not found: {rel}")
            continue
        data = _analysis(path)
        line_count = data.line_count
        if line_count > _MAX_FILE_LINES:
            violations.append(f"repo-root file too large: {line_count} lines: {rel}")
        classes = list(data.top_level_classes)
        if len(classes) > 1:
            violations.append(f"repo-root multiple classes: {rel}: {classes}")
        for lineno, outer, inner in data.nested_classes:
            violations.append(f"repo-root nested class: {rel}:{lineno}: {outer}.{inner}")
        for lineno, line in data.bypass_comments:
            violations.append(f"repo-root bypass comment: {rel}:{lineno}: {line}")
    return violations


def _load_toml_root(path: Path) -> dict[str, object] | None:
    try:
        parsed: object = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    return parsed


def _nested_table(root: dict[str, object], *keys: str) -> dict[str, object]:
    current: object = root
    for key in keys:
        if not isinstance(current, dict):
            return {}
        current = current.get(key)
    if not isinstance(current, dict):
        return {}
    return current


def _sdist_include_entries(pyproject: dict[str, object]) -> list[str] | None:
    sdist = _nested_table(pyproject, "tool", "hatch", "build", "targets", "sdist")
    include = sdist.get("include")
    if not isinstance(include, list):
        return None
    entries: list[str] = []
    for item in include:
        if not isinstance(item, str):
            return None
        entries.append(item)
    return entries


def _collect_packaging_config_violations(repo_root: Path) -> list[str]:
    violations: list[str] = []
    pyproject = _load_toml_root(repo_root / _PYPROJECT_NAME)
    if pyproject is None:
        violations.append(f"packaging config unreadable: {_PYPROJECT_NAME}")
        return violations
    entries = _sdist_include_entries(pyproject)
    if entries is None:
        violations.append(
            "packaging config missing sdist include list: "
            f"{_PYPROJECT_NAME}: [tool.hatch.build.targets.sdist] include"
        )
        return violations
    if _SDIST_ROOT_SHIM_ENTRY not in entries:
        violations.append(
            "packaging config sdist include missing root shim: "
            f"{_PYPROJECT_NAME}: {_SDIST_ROOT_SHIM_ENTRY}"
        )
    return violations


def collect_violations(repo_root: Path = REPO_ROOT) -> list[str]:
    package_files = _all_py_files(repo_root / "ralph")
    boundary_violations = [
        violation
        for path in package_files
        for violation in collect_boundary_violations(
            str(path.relative_to(repo_root)), _read_path(path)
        )
    ]
    git_plumbing_violations = [
        violation
        for path in package_files
        for violation in collect_git_plumbing_violations(
            str(path.relative_to(repo_root)), _read_path(path)
        )
    ]
    return (
        _collect_source_violations(repo_root)
        + _collect_repo_root_violations(repo_root)
        + _collect_packaging_config_violations(repo_root)
        + boundary_violations
        + git_plumbing_violations
    )


def main(argv: list[str] | None = None, *, minimum_files: int = _MIN_FILES_PER_SCANNED_DIR) -> int:
    args = sys.argv[1:] if argv is None else argv
    repo_root = Path(args[0]) if args else REPO_ROOT
    for name in _SCANNED_DIRS:
        base = repo_root / name
        if report_too_few_files(base, len(_all_py_files(base)), minimum_files):
            return 2
    violations = collect_violations(repo_root)
    if violations:
        sys.stdout.write("Repo-structure policy violations:\n")
        for violation in sorted(violations):
            sys.stdout.write(f"  {violation}\n")
        sys.stdout.write(f"\n{len(violations)} violation(s). See AGENTS.md 'Non-negotiables'.\n")
        return 1
    sys.stdout.write(
        "Repo-structure audit: OK (file size, class-per-module, private imports, bypass comments, packaging config)\n"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
