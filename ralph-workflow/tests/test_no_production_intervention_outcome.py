from __future__ import annotations

import ast
import functools
import io
import re
import tokenize
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest

if TYPE_CHECKING:
    from collections.abc import Mapping

type _Site = tuple[str, str, str]

RALPH_TEST_CHANGE_REASONS: dict[str, str] = {
    "test_no_production_module_produces_an_intervention_outcome.release_refused_publication_record": (
        "auto_integrate_record.py gained the gate-refusal release helpers above the allow-listed "
        "RAISE_DIAGNOSTIC_INTERVENTION site, which moved from line 764 to 783 unchanged"
    ),
    "auto_integrate_record allow-list line 774": (
        "user requirement: the gate never refuses a landing, so the gate-refusal release helper "
        "was deleted and the allow-listed RAISE_DIAGNOSTIC_INTERVENTION site moved from line 783 "
        "to 774 unchanged"
    ),
    "auto_integrate_record allow-list line 775": (
        "IntegrationRecord gained the config_failure_file field above the allow-listed "
        "RAISE_DIAGNOSTIC_INTERVENTION site, which moved from line 774 to 775 unchanged"
    ),
    "status bar allow-list line": "the retained legacy attention key moved from line 139 to 140 when 429c3fa23 added the read_attr import above it; the guarded literal and its justification are unchanged",
    "allow-lists without line numbers": (
        "each allowed site is now found by its file, its function or assignment and its whole "
        "line, and covers one place, so an unrelated line above it no longer turns the guard red"
    ),
}

_PRODUCTION_ROOT: Final = Path(__file__).resolve().parent.parent / "ralph"

_NEEDLES: Final = (
    "IntegrationAction.REQUIRE_INTERVENTION",
    "RAISE_DIAGNOSTIC_INTERVENTION",
    "diagnostic_intervention_required",
    "REPORT_INTERVENTION_REQUIRED",
)
_DISPLAY_NEEDLE: Final = "INTERVENTION_REQUIRED"

_INTEGRATION_ACTION_PRODUCER_MODULE: Final = "pipeline/_integration_action.py"

_REQUIRE_INTERVENTION_PRODUCER: Final = re.compile(
    r"\breturn\s+IntegrationAction\.REQUIRE_INTERVENTION\b"
    r"|\belse\s+IntegrationAction\.REQUIRE_INTERVENTION\b"
    r"|(?<![=!])=\s*IntegrationAction\.REQUIRE_INTERVENTION\b"
)

_DIAGNOSTIC_INTERVENTION_EMITTER: Final = re.compile(r"\bRAISE_DIAGNOSTIC_INTERVENTION\b")

_DIAGNOSTIC_FLAG_TRUE_SET: Final = re.compile(
    r"\bdiagnostic_intervention_required\s*=\s*True\b"
    r"|[\"']diagnostic_intervention_required[\"']\s*:\s*True\b"
)

_PHASE_DECISION_PRODUCER: Final = re.compile(
    r"\breturn\s+PhaseDecision\.REPORT_INTERVENTION_REQUIRED\b"
)

_DISPLAY_MAPPING: Final = re.compile(
    r"^\s*[\"'](?P<key>[a-z_]+)[\"']\s*:\s*\(?\s*"
    r"(?:OperationDisplayState\.)?[\"']?INTERVENTION_REQUIRED\b"
)

_RETIRED_DISPLAY_KEYS: Final = frozenset(
    {
        "intervention_required",
        "intervention",
        "diagnostic_intervention_required",
        "require_intervention",
        "report_intervention_required",
        "unknown",
    }
)

_ALLOW_DIAGNOSTIC_EMITTERS: Final = {
    (
        "pipeline/auto_integrate_transition.py",
        "RAISE_DIAGNOSTIC_INTERVENTION",
        "RAISE_DIAGNOSTIC_INTERVENTION = Transition(",
    ): ("retired transition definition kept ONLY as a legacy-payload parsing input"),
    (
        "pipeline/auto_integrate_transition.py",
        "RAISE_DIAGNOSTIC_INTERVENTION",
        '"RAISE_DIAGNOSTIC_INTERVENTION",',
    ): ("retired transition definition kept ONLY as a legacy-payload parsing input"),
    (
        "pipeline/auto_integrate_transition.py",
        "_register_all_transitions.transitions",
        "RAISE_DIAGNOSTIC_INTERVENTION,",
    ): ("registration of the retired transition into the closed Transition.ALL set"),
    ("pipeline/auto_integrate_transition.py", "__all__", '"RAISE_DIAGNOSTIC_INTERVENTION",'): (
        "__all__ export of the retired transition name"
    ),
    (
        "pipeline/auto_integrate_record.py",
        "from ralph.pipeline.auto_integrate_transition import",
        "RAISE_DIAGNOSTIC_INTERVENTION,",
    ): ("import of the retired transition name for re-export via __all__ (legacy parsing surface)"),
    ("pipeline/auto_integrate_record.py", "__all__", '"RAISE_DIAGNOSTIC_INTERVENTION",'): (
        "__all__ re-export of the retired transition name (parsing surface)"
    ),
}

_ALLOW_PHASE_DECISION_PRODUCERS: Final = {
    (
        "pipeline/_pipeline_state_machine.py",
        "_check_blocking_decision",
        "return PhaseDecision.REPORT_INTERVENTION_REQUIRED",
    ): (
        "reachable only from legacy checkpoint outcome values (retired INTERVENTION_REQUIRED / DIAGNOSTIC_INTERVENTION_REQUIRED / UNKNOWN) loaded from disk; the live LADDER_ESCALATION escalation returns BLOCK_FOR_RECOVERY before this line"
    ),
}

_ALLOW_DISPLAY_MAPPINGS: Final = {
    (
        "display/status_bar.py",
        "ATTENTION_PRESENTATION",
        '"intervention_required": ("INTERVENTION_REQUIRED", "error", "theme.status.error"),',
    ): (
        "ATTENTION_PRESENTATION retains the retired attention key for legacy checkpoint rendering; live ladder escalation renders as evidence_diagnosis"
    ),
    (
        "display/auto_integrate_message.py",
        "_LEGACY_ACTION_DISPLAY_MAP",
        '"intervention_required": OperationDisplayState.INTERVENTION_REQUIRED.value,',
    ): ("_LEGACY_ACTION_DISPLAY_MAP: retired action strings kept for legacy-payload parsing only"),
    (
        "display/auto_integrate_message.py",
        "_LEGACY_ACTION_DISPLAY_MAP",
        '"intervention": OperationDisplayState.INTERVENTION_REQUIRED.value,',
    ): ("_LEGACY_ACTION_DISPLAY_MAP: retired action strings kept for legacy-payload parsing only"),
    (
        "display/auto_integrate_message.py",
        "_LEGACY_ACTION_DISPLAY_MAP",
        '"diagnostic_intervention_required": OperationDisplayState.INTERVENTION_REQUIRED.value,',
    ): ("_LEGACY_ACTION_DISPLAY_MAP: retired action strings kept for legacy-payload parsing only"),
    (
        "display/auto_integrate_message.py",
        "_LEGACY_ACTION_DISPLAY_MAP",
        '"unknown": OperationDisplayState.INTERVENTION_REQUIRED.value,',
    ): (
        "fail-closed rendering of an unrecognised legacy action string; the live ladder escalation maps to EVIDENCE_DIAGNOSIS"
    ),
    (
        "display/auto_integrate_message.py",
        "_ACTION_TO_DISPLAY_STATE",
        '"require_intervention": OperationDisplayState.INTERVENTION_REQUIRED,',
    ): (
        "_ACTION_TO_DISPLAY_STATE retains the retired action name so legacy records display without inventing behavior"
    ),
    (
        "display/auto_integrate_message.py",
        "_ACTION_TO_DISPLAY_STATE",
        '"intervention": OperationDisplayState.INTERVENTION_REQUIRED,',
    ): (
        "_ACTION_TO_DISPLAY_STATE retains the retired action name so legacy records display without inventing behavior"
    ),
    (
        "display/auto_integrate_message.py",
        "_ACTION_TO_DISPLAY_STATE",
        '"intervention_required": OperationDisplayState.INTERVENTION_REQUIRED,',
    ): (
        "_ACTION_TO_DISPLAY_STATE retains the retired action name so legacy records display without inventing behavior"
    ),
    (
        "display/auto_integrate_message.py",
        "_ACTION_TO_DISPLAY_STATE",
        '"diagnostic_intervention_required": OperationDisplayState.INTERVENTION_REQUIRED,',
    ): (
        "_ACTION_TO_DISPLAY_STATE retains the retired action name so legacy records display without inventing behavior"
    ),
}


def _scope_name(node: ast.stmt) -> str | None:
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return node.name
    if isinstance(node, ast.ImportFrom):
        return f"from {node.module} import"
    if isinstance(node, ast.Assign):
        return ast.unparse(node.targets[0])
    if isinstance(node, ast.AnnAssign):
        return ast.unparse(node.target)
    return None


def _line_scopes(tree: ast.Module) -> dict[int, str]:
    scopes: dict[int, str] = {}
    pending: list[tuple[ast.AST, str]] = [(tree, "")]
    while pending:
        parent, outer = pending.pop()
        for node in ast.iter_child_nodes(parent):
            scope = outer
            if isinstance(node, ast.stmt) and (name := _scope_name(node)) is not None:
                scope = f"{outer}.{name}" if outer else name
                last = node.lineno if node.end_lineno is None else node.end_lineno
                scopes.update(dict.fromkeys(range(node.lineno, last + 1), scope))
            pending.append((node, scope))
    return scopes


def _comment_and_docstring_lines(source: str, tree: ast.Module) -> set[int]:
    dropped: set[int] = set()
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            dropped.add(token.start[0])
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", [])
            if not body:
                continue
            first = body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                end = first.end_lineno if first.end_lineno is not None else first.lineno
                dropped.update(range(first.lineno, end + 1))
    return dropped


@functools.cache
def _code_lines(source: str) -> tuple[tuple[int, str, str], ...]:
    tree = ast.parse(source)
    dropped = _comment_and_docstring_lines(source, tree)
    scopes = _line_scopes(tree)
    return tuple(
        (number, scopes.get(number, ""), text.strip())
        for number, text in enumerate(source.splitlines(), start=1)
        if number not in dropped and text.strip()
    )


@functools.lru_cache(maxsize=1)
def _production_sources() -> tuple[tuple[str, str], ...]:
    sources: dict[str, str] = {}
    for path in sorted(_PRODUCTION_ROOT.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if any(needle in source for needle in (*_NEEDLES, _DISPLAY_NEEDLE)):
            sources[str(path.relative_to(_PRODUCTION_ROOT))] = source
    return tuple(sources.items())


def _check_allow_list(
    site: _Site,
    lineno: int,
    allow_list: Mapping[_Site, str],
    hits: set[_Site],
    violations: list[str],
) -> None:
    rel, scope, text = site
    if site not in allow_list:
        violations.append(f"{rel}:{lineno}: un-allow-listed site in {scope or 'module'}: {text}")
    elif site in hits:
        violations.append(f"{rel}:{lineno}: second copy of an allow-listed site: {text}")
    hits.add(site)


def _stale_entries(allow_list: Mapping[_Site, str], hits: set[_Site]) -> list[str]:
    return [
        f"{rel}: stale allow-list entry (site no longer matched) in {scope}: {text}"
        for rel, scope, text in sorted(allow_list.keys() - hits)
    ]


def _scan_line(
    site: _Site,
    lineno: int,
    emitter_hits: set[_Site],
    decision_hits: set[_Site],
    display_hits: set[_Site],
    violations: list[str],
) -> None:
    rel, _, text = site
    if _REQUIRE_INTERVENTION_PRODUCER.search(text) and rel != _INTEGRATION_ACTION_PRODUCER_MODULE:
        violations.append(
            f"{rel}:{lineno}: production module produces "
            f"IntegrationAction.REQUIRE_INTERVENTION: {text}"
        )
    if _DIAGNOSTIC_INTERVENTION_EMITTER.search(text):
        _check_allow_list(site, lineno, _ALLOW_DIAGNOSTIC_EMITTERS, emitter_hits, violations)
    if _DIAGNOSTIC_FLAG_TRUE_SET.search(text):
        violations.append(
            f"{rel}:{lineno}: production module sets diagnostic_intervention_required=True: {text}"
        )
    if _PHASE_DECISION_PRODUCER.search(text):
        _check_allow_list(site, lineno, _ALLOW_PHASE_DECISION_PRODUCERS, decision_hits, violations)
    if not rel.startswith("display/"):
        return
    mapping = _DISPLAY_MAPPING.search(text)
    if mapping is None:
        return
    key = mapping.group("key")
    if key not in _RETIRED_DISPLAY_KEYS:
        violations.append(
            f"{rel}:{lineno}: display module maps live state {key!r} to "
            f"INTERVENTION_REQUIRED: {text}"
        )
    else:
        _check_allow_list(site, lineno, _ALLOW_DISPLAY_MAPPINGS, display_hits, violations)


def _scan_tree(sources: dict[str, str] | tuple[tuple[str, str], ...]) -> list[str]:
    violations: list[str] = []
    emitter_hits: set[_Site] = set()
    decision_hits: set[_Site] = set()
    display_hits: set[_Site] = set()

    items = sources.items() if isinstance(sources, dict) else sources
    for rel, source in sorted(items):
        for lineno, scope, text in _code_lines(source):
            _scan_line(
                (rel, scope, text), lineno, emitter_hits, decision_hits, display_hits, violations
            )

    violations.extend(_stale_entries(_ALLOW_DIAGNOSTIC_EMITTERS, emitter_hits))
    violations.extend(_stale_entries(_ALLOW_PHASE_DECISION_PRODUCERS, decision_hits))
    violations.extend(_stale_entries(_ALLOW_DISPLAY_MAPPINGS, display_hits))
    return violations


@pytest.mark.timeout_seconds(5)
def test_no_production_module_produces_an_intervention_outcome() -> None:
    violations = _scan_tree(_production_sources())
    assert not violations, "intervention-outcome guard violations:\n" + "\n".join(violations)


def test_the_guard_catches_an_injected_intervention_producer() -> None:
    injected = {
        "pipeline/fake_decider.py": (
            "from ralph.pipeline._integration_action import IntegrationAction\n"
            "\n"
            "\n"
            "def decide(record: object) -> IntegrationAction:\n"
            "    return IntegrationAction.REQUIRE_INTERVENTION\n"
        ),
        "pipeline/fake_writer.py": (
            "def write() -> dict[str, bool]:\n"
            "    return {'diagnostic_intervention_required': True}\n"
        ),
        "display/fake_display.py": (
            "DISPLAY = {\n"
            '    "ladder_escalation": OperationDisplayState.INTERVENTION_REQUIRED,\n'
            "}\n"
        ),
    }
    violations = _scan_tree(injected)
    joined = "\n".join(violations)
    assert "fake_decider.py:5" in joined
    assert "fake_writer.py:2" in joined
    assert "fake_display.py:2" in joined


_RECORD = "pipeline/auto_integrate_record.py"
_EXPORT = '    "RAISE_DIAGNOSTIC_INTERVENTION",\n'


def _with_changed_record(old: str, new: str) -> dict[str, str]:
    sources = dict(_production_sources())
    assert sources[_RECORD].count(old) == 1
    return {**sources, _RECORD: sources[_RECORD].replace(old, new)}


def test_lines_added_above_an_allowed_site_do_not_matter() -> None:
    moved = _with_changed_record(
        "\nclass IntegrationRecord(", "\n_ADDED_ABOVE = 1\n\n\nclass IntegrationRecord("
    )
    assert _scan_tree(moved) == []


@pytest.mark.parametrize(
    ("replacement", "complaint"),
    [
        (_EXPORT * 2, "second copy of an allow-listed site"),
        ("", "stale allow-list entry"),
        (_EXPORT.replace(",", ", *EXTRA,"), "un-allow-listed site in __all__"),
    ],
    ids=["copied", "removed", "reworded"],
)
def test_a_changed_site_is_reported(replacement: str, complaint: str) -> None:
    assert complaint in "\n".join(_scan_tree(_with_changed_record(_EXPORT, replacement)))


def test_the_same_text_in_another_function_is_reported() -> None:
    sources = _with_changed_record(
        "\nclass IntegrationRecord(",
        "\ndef emit() -> tuple[object, ...]:\n    return (\n        RAISE_DIAGNOSTIC_INTERVENTION,\n"
        "    )\n\n\nclass IntegrationRecord(",
    )
    assert "un-allow-listed site in emit" in "\n".join(_scan_tree(sources))
