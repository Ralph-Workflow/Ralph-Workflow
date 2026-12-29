from __future__ import annotations

import ast
from typing import Final

_GIT_RUNNER_NAMES: Final[frozenset[str]] = frozenset({"run_git", "route_run_git"})
_FORBIDDEN_SUBCOMMANDS: Final[frozenset[str]] = frozenset({"commit", "hook"})
_ALLOWED_HOOKS_PATHS: Final[frozenset[str]] = frozenset({"/dev/null", "NUL", "nul"})
_OPTION_WITH_ARG: Final[frozenset[str]] = frozenset(
    {"-C", "--git-dir", "--work-tree", "--namespace", "--config-env"}
)


def _call_name(func: ast.AST) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _literal_tokens(node: ast.AST) -> list[str | None] | None:
    if not isinstance(node, ast.Tuple | ast.List):
        return None
    tokens: list[str | None] = []
    for elt in node.elts:
        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
            tokens.append(elt.value)
        else:
            tokens.append(None)
    return tokens


def _check_tokens(relative_path: str, lineno: int, argv_items: list[str | None]) -> list[str]:
    violations: list[str] = []
    idx = 0
    total = len(argv_items)
    while idx < total:
        arg = argv_items[idx]
        if arg is None:
            idx += 1
            continue
        if arg == "-c" and idx + 1 < total:
            config_val = argv_items[idx + 1]
            if config_val is not None:
                key, sep, value = config_val.partition("=")
                if sep and key.casefold() == "core.hookspath" and value not in _ALLOWED_HOOKS_PATHS:
                    violations.append(
                        f"git hook override forbidden: {relative_path}:{lineno}: {config_val}"
                    )
            idx += 2
            continue
        if arg in _OPTION_WITH_ARG and idx + 1 < total:
            idx += 2
            continue
        if arg.startswith("-"):
            idx += 1
            continue
        if arg in _FORBIDDEN_SUBCOMMANDS:
            violations.append(
                f"git porcelain/hook subcommand forbidden (use plumbing): "
                f"{relative_path}:{lineno}: git {arg}"
            )
        break
    return violations


def collect_git_plumbing_violations(relative_path: str, source: str) -> list[str]:
    if relative_path.startswith("ralph/testing/"):
        return []
    if "run_git" not in source and "route_run_git" not in source:
        return []
    try:
        tree = ast.parse(source, filename=relative_path)
    except SyntaxError:
        return []
    violations: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if _call_name(node.func) not in _GIT_RUNNER_NAMES:
            continue
        if not node.args:
            continue
        tokens = _literal_tokens(node.args[0])
        if tokens is None:
            continue
        violations.extend(_check_tokens(relative_path, node.lineno, tokens))
    return violations


__all__ = ["collect_git_plumbing_violations"]
