from __future__ import annotations

from typing import TYPE_CHECKING

from ralph.mcp.tools._shown_diagnostics import shown_diagnostics

if TYPE_CHECKING:
    from ralph.mcp.artifacts.markdown import Diagnostic


def severity_counts(diagnostics: list[Diagnostic]) -> dict[str, int]:
    counts = {"error": 0, "warning": 0, "info": 0}
    for diagnostic in diagnostics:
        if diagnostic.severity in counts:
            counts[diagnostic.severity] += 1
    return counts


def diagnostic_payloads(diagnostics: list[Diagnostic]) -> list[dict[str, object]]:
    return [_diagnostic_payload(item) for item in shown_diagnostics(diagnostics)]


def _diagnostic_payload(diagnostic: Diagnostic) -> dict[str, object]:
    return {
        "line": diagnostic.line,
        "section": diagnostic.section,
        "rule_id": diagnostic.rule_id,
        "message": diagnostic.message,
        "severity": diagnostic.severity,
    }


__all__ = ["diagnostic_payloads", "severity_counts"]
