from __future__ import annotations

from typing import TYPE_CHECKING, Final, Literal

from ralph.mcp.artifacts.markdown import Diagnostic, parse_markdown_document
from ralph.mcp.multimodal._media_registry import registry_payload, registry_rows
from ralph.mcp.multimodal.pictured_project import surely_differ
from ralph.mcp.tools.client_tool_names import name_tools_for_connected_client
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

_SETS: Final = {"before_handles": "before", "after_handles": "after"}
_NAMED: Final = 20


def mixed_set_diagnostics(
    workspace_root: Path, verdict: dict[str, object], content: str
) -> list[Diagnostic]:
    if verdict.get("status") != "pass":
        return []
    rows = registry_rows(registry_payload(FsWorkspace(workspace_root)))
    section = parse_markdown_document(content)[0].section("Verdict")
    line = 1 if section is None else section.line
    found: list[Diagnostic] = []
    for field, name in _SETS.items():
        handles = verdict.get(field)
        cited = {str(uri) for uri in handles} if isinstance(handles, list | tuple) else set()
        pictures = [row for row in rows if row.get("uri") in cited]
        older, unknown = _older_and_unknown(pictures)
        if older:
            found.append(_diagnostic(line, "DV014", _refusal(name, older), "error"))
        if unknown:
            found.append(_diagnostic(line, "DV015", _note(name, unknown), "warning"))
    return found


def _diagnostic(
    line: int, rule: str, text: str, severity: Literal["error", "warning"]
) -> Diagnostic:
    return Diagnostic(line, "Verdict", rule, name_tools_for_connected_client(text), severity)


def _older_and_unknown(
    pictures: Sequence[dict[str, str]],
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    if len(pictures) == 1:
        return [], []
    earlier = [row for row in pictures if row.get("from_an_earlier_call")]
    if len({row.get("capture_call", "") for row in pictures}) <= 1:
        return [], earlier
    newest = next((row["project"] for row in reversed(pictures) if row.get("project")), "")
    compared = [(row, surely_differ(row.get("project", ""), newest)) for row in pictures]
    older = [row for row, differs in compared if differs]
    unknown = [row for row, differs in compared if differs is None or row in earlier]
    return older, [row for row in unknown if row not in older]


def _names(pictures: Sequence[dict[str, str]]) -> str:
    named = [f"{row.get('picture') or row.get('title')} ({row['uri']})" for row in pictures]
    rest = len(named) - _NAMED
    return ", ".join([*named[:_NAMED], *([f"and {rest} more"] if rest > 0 else [])])


def _refusal(name: str, older: Sequence[dict[str, str]]) -> str:
    targets = ", ".join(sorted({repr(row["target"]) for row in older}))
    way_out = (
        "The state before the change cannot be taken again: cite the before pictures of one "
        "media_capture call only. If none of them has all pictures"
        if name == "before"
        else f"Call media_capture with target {targets} and use the new handles instead of these. "
        "If a picture cannot be taken again"
    )
    return (
        f"verdict 'pass' is not possible: the {name} pictures do not show one version. Files of "
        f"the project changed after these were taken and before the others: {_names(older)}. "
        f"{way_out}, submit 'blocked' and name what is missing in the summary. A fault that you "
        "found can still be reported as 'fail' with its findings"
    )


def _note(name: str, unknown: Sequence[dict[str, str]]) -> str:
    return (
        f"Ralph Workflow cannot tell whether these {name} pictures show the same version as the "
        f"others, because they come from another media_capture call: {_names(unknown)}. If you "
        "changed, rebuilt or restarted the app in between, take them again. This is a note and "
        "refuses nothing"
    )


__all__ = ["mixed_set_diagnostics"]
