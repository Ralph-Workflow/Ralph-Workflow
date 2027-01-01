from __future__ import annotations

from typing import TYPE_CHECKING, Final

from ralph.mcp.artifacts.markdown import Diagnostic, parse_markdown_document
from ralph.mcp.multimodal._media_registry import registry_payload, registry_rows
from ralph.mcp.tools.client_tool_names import name_tools_for_connected_client
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from pathlib import Path

_HANDLE_FIELDS: Final = ("before_handles", "after_handles")


def incomplete_set_diagnostics(
    workspace_root: Path, verdict: dict[str, object], content: str
) -> list[Diagnostic]:
    if verdict.get("status") != "pass":
        return []
    missing = {
        row.get("uri", ""): row.get("missing_pictures", "")
        for row in registry_rows(registry_payload(FsWorkspace(workspace_root)))
    }
    section = parse_markdown_document(content)[0].section("Verdict")
    found: list[Diagnostic] = []
    for field in _HANDLE_FIELDS:
        gaps = {gap: uri for uri in _handles(verdict, field) if (gap := missing.get(uri))}
        found.extend(
            Diagnostic(
                1 if section is None else section.line,
                "Verdict",
                "DV013",
                name_tools_for_connected_client(
                    f"verdict 'pass' is not possible: {uri} in {field} belongs to an incomplete "
                    f"set. Missing pictures: {gap}. Call media_capture with the same target once "
                    "more if you have not repeated it yet or if its last `next_step` asks for it, "
                    "and use the handles of the complete set. If it failed again, submit no "
                    "design_verdict and name the missing pictures in your result. A "
                    "fault that you found can still be reported as 'fail' with its findings"
                ),
            )
            for gap, uri in gaps.items()
        )
    return found


def _handles(verdict: dict[str, object], field: str) -> list[str]:
    handles = verdict.get(field)
    return [str(uri) for uri in handles] if isinstance(handles, list | tuple) else []
