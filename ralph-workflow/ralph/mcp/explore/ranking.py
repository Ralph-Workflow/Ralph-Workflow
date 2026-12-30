from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final

SEARCH_EXACT_BASENAME: Final[int] = 100
SEARCH_SYMBOL_DEFINITION: Final[int] = 80
SEARCH_SYMBOL_MENTION: Final[int] = 60
SEARCH_GIT_CHANGED: Final[int] = 40
SEARCH_ROLE_REQUESTED: Final[int] = 30
SEARCH_GRAPH_NEIGHBOR: Final[int] = 20
SEARCH_GENERATED_PENALTY: Final[int] = -50

INDEXED_COMPONENT_NOT_AVAILABLE: Final[str] = "no_indexed_data"


@dataclass(frozen=True, slots=True)
class RankedItem:
    key: str
    score: int = 0
    reasons: tuple[str, ...] = field(default_factory=tuple)
    line: int | None = None
    evidence_id: str | None = None
    path: str = ""

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {
            "path": self.path,
            "score": self.score,
            "score_reasons": list(self.reasons),
        }
        if self.line is not None:
            out["line"] = self.line
        if self.evidence_id is not None:
            out["evidence_id"] = self.evidence_id
        return out


def is_generated_path(path: str) -> bool:
    lowered = path.lower()
    return (
        lowered.startswith("vendor/")
        or "/vendor/" in lowered
        or lowered.startswith("build/")
        or lowered.startswith("dist/")
        or "/generated/" in lowered
        or lowered.endswith(".min.js")
    )


def is_source_role(path: str) -> bool:
    lowered = path.lower()
    return lowered.endswith((".py", ".md", ".markdown", ".json", ".yaml", ".yml", ".toml"))


def is_test_role(path: str) -> bool:
    lowered = path.lower()
    return (
        "/tests/" in lowered
        or lowered.startswith("tests/")
        or "/test/" in lowered
        or lowered.startswith("test_")
        or "_test.py" in lowered
        or ".test." in lowered
    )


def is_docs_role(path: str) -> bool:
    lowered = path.lower()
    if (
        "/docs/" in lowered
        or lowered.startswith("docs/")
        or "/doc/" in lowered
        or lowered.startswith("doc/")
        or "/documentation/" in lowered
    ):
        return True
    name = lowered.rsplit("/", maxsplit=1)[-1]
    return name in {
        "readme.md",
        "readme.rst",
        "readme.txt",
        "license.md",
        "license",
        "license.txt",
        "license.rst",
        "contributing.md",
        "code_of_conduct.md",
        "changelog.md",
        "changes.md",
    }


def is_config_role(path: str) -> bool:
    lowered = path.lower()
    if lowered.endswith(
        (
            ".toml",
            ".yaml",
            ".yml",
            ".cfg",
            ".ini",
            ".json",
        )
    ):
        return True
    name = lowered.rsplit("/", maxsplit=1)[-1]
    if not name:
        return False
    if name.startswith("."):
        config_dotfiles = {
            ".gitignore",
            ".gitattributes",
            ".gitkeep",
            ".editorconfig",
            ".ruff.toml",
            ".ruff_cache",
            ".mypy.ini",
            ".flake8",
            ".pylintrc",
            ".env",
            ".env.example",
            ".envrc",
        }
        return name in config_dotfiles
    config_names = {
        "makefile",
        "dockerfile",
        "vagrantfile",
        "rakefile",
        "tox.ini",
        "noxfile.py",
        "pyproject.toml",
        "setup.cfg",
        "setup.py",
        "requirements.txt",
        "poetry.lock",
        "uv.lock",
        "package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "tsconfig.json",
        "package.json",
        "gemfile",
        ".gitlab-ci.yml",
        ".github",
    }
    return name in config_names or name.endswith(
        ("-config.json", "-config.yaml", "-config.yml", "-config.toml")
    )


def is_generated_role(path: str) -> bool:
    lowered = path.lower()
    if (
        lowered.startswith("vendor/")
        or "/vendor/" in lowered
        or lowered.startswith("node_modules/")
        or "/node_modules/" in lowered
        or lowered.startswith(".venv/")
        or "/.venv/" in lowered
        or lowered.startswith("__pycache__/")
        or "/__pycache__/" in lowered
        or lowered.startswith("dist/")
        or "/dist/" in lowered
        or lowered.startswith("build/")
        or "/build/" in lowered
        or lowered.startswith(".ruff_cache/")
        or "/.ruff_cache/" in lowered
        or lowered.startswith(".mypy_cache/")
        or "/.mypy_cache/" in lowered
        or lowered.startswith(".pytest_cache/")
        or "/.pytest_cache/" in lowered
        or lowered.startswith("target/")
        or "/target/" in lowered
    ):
        return True
    name = lowered.rsplit("/", maxsplit=1)[-1]
    return (
        name in {"package-lock.json", "yarn.lock", "pnpm-lock.yaml"}
        or name.endswith(".min.js")
        or name.endswith(".min.css")
        or name.endswith(".generated.py")
        or name.endswith("_pb2.py")
        or name.endswith("_pb2.pyi")
        or name.endswith(".pb.go")
    )


_ROLE_PREDICATES = {
    "source": is_source_role,
    "test": is_test_role,
    "docs": is_docs_role,
    "config": is_config_role,
    "generated": is_generated_role,
}


def matches_role(path: str, role: str) -> bool:
    predicate = _ROLE_PREDICATES.get(role)
    if predicate is None:
        return False
    return predicate(path)


def sort_ranked(items: list[RankedItem]) -> list[RankedItem]:

    def _sort_key(item: RankedItem) -> tuple[int, str, int, str]:
        line_value: int = item.line if item.line is not None else -1
        return (-item.score, item.path, line_value, item.evidence_id or "")

    return sorted(items, key=_sort_key)


def score_search_file(
    *,
    candidate_path: str,
    basename: str,
    role_requested: str | None,
    is_git_changed: bool,
    contains_symbol: str | None = None,
) -> RankedItem:
    score = 0
    reasons: list[str] = []

    basename_match = candidate_path.rsplit("/", maxsplit=1)[-1] == basename
    if basename_match:
        score += SEARCH_EXACT_BASENAME
        reasons.append(f"+{SEARCH_EXACT_BASENAME} exact_path_basename")
    else:
        reasons.append(f"+0 symbol_definition:{INDEXED_COMPONENT_NOT_AVAILABLE}")
        reasons.append(f"+0 symbol_mention:{INDEXED_COMPONENT_NOT_AVAILABLE}")
        reasons.append(f"+0 graph_neighbor:{INDEXED_COMPONENT_NOT_AVAILABLE}")

    if is_git_changed:
        score += SEARCH_GIT_CHANGED
        reasons.append(f"+{SEARCH_GIT_CHANGED} git_changed_path")

    if role_requested in {"source", "test"} and (
        (role_requested == "source" and is_source_role(candidate_path))
        or (role_requested == "test" and is_test_role(candidate_path))
    ):
        score += SEARCH_ROLE_REQUESTED
        reasons.append(f"+{SEARCH_ROLE_REQUESTED} role_requested={role_requested}")

    if contains_symbol is not None:
        score += SEARCH_SYMBOL_MENTION
        reasons.append(
            f"+{SEARCH_SYMBOL_MENTION} symbol_mention (contains_symbol={contains_symbol})"
        )

    if is_generated_path(candidate_path):
        score += SEARCH_GENERATED_PENALTY
        reasons.append(f"{SEARCH_GENERATED_PENALTY} generated_or_vendor_path")

    return RankedItem(
        key=candidate_path,
        score=score,
        reasons=tuple(reasons),
        path=candidate_path,
    )


__all__ = [
    "INDEXED_COMPONENT_NOT_AVAILABLE",
    "SEARCH_EXACT_BASENAME",
    "SEARCH_GENERATED_PENALTY",
    "SEARCH_GIT_CHANGED",
    "SEARCH_GRAPH_NEIGHBOR",
    "SEARCH_ROLE_REQUESTED",
    "SEARCH_SYMBOL_DEFINITION",
    "SEARCH_SYMBOL_MENTION",
    "RankedItem",
    "is_config_role",
    "is_docs_role",
    "is_generated_path",
    "is_generated_role",
    "is_source_role",
    "is_test_role",
    "matches_role",
    "score_search_file",
    "sort_ranked",
]
