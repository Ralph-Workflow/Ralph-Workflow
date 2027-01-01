from __future__ import annotations

import re
import sqlite3
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol, TypeGuard, cast

from ralph._typed_attrs import attr_or_none
from ralph.mcp.explore.index_guard import index_bypassed, index_is_bypassed, report_index_error
from ralph.mcp.explore.store import ExploreStore
from ralph.mcp.protocol._mcp_capability import McpCapability
from ralph.mcp.tools.bridge._argument_names import with_schema_names
from ralph.mcp.tools.bridge._lazy_tool_handler import LazyToolHandler
from ralph.mcp.tools.bridge._registered_tool import RegisteredTool
from ralph.mcp.tools.bridge._spec_helpers import _is_approved
from ralph.mcp.tools.bridge._tool_bridge_error import ToolBridgeError
from ralph.mcp.tools.bridge._tool_dispatch_error import ToolDispatchError
from ralph.mcp.tools.bridge._tool_registration_error import ToolRegistrationError
from ralph.mcp.tools.capability_denied_error import CapabilityDeniedError
from ralph.mcp.tools.client_tool_names import connected_client_prefix
from ralph.mcp.tools.invalid_params_error import InvalidParamsError
from ralph.mcp.tools.names import RalphToolName
from ralph.mcp.tools.tool_content import ToolContent
from ralph.mcp.tools.tool_error import ToolError
from ralph.mcp.tools.tool_result import ToolResult

if TYPE_CHECKING:
    from collections.abc import Callable

    from ralph.mcp.tools.bridge._registration_handler import RegistrationHandler
    from ralph.mcp.tools.bridge._tool_definition import ToolDefinition
    from ralph.mcp.tools.bridge._tool_metadata import ToolMetadata
    from ralph.mcp.tools.bridge._tool_spec import ToolSpec
    from ralph.mcp.tools.bridge._types import JsonObject

_INDEX_READING_CAPABILITIES: Final[frozenset[str]] = frozenset(
    {
        McpCapability.WORKSPACE_READ.value,
        McpCapability.WORKSPACE_METADATA_READ.value,
        McpCapability.GIT_STATUS_READ.value,
        McpCapability.GIT_DIFF_READ.value,
    }
)

_INVENTED_PREFIXES: tuple[str, ...] = (
    "ralph_mcp__",
    "mcp__ralph__",
    "ralph__",
    "ralph_",
    "ralph-",
    "ralph.",
)

_NAME_EVERY_CLIENT_KEEPS: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9_]+")

_RETIRED_JSON_TOOL_REPLACEMENTS: dict[str, str] = {
    "ralph_submit_artifact": "ralph_submit_md_artifact",
    "ralph_submit_plan_section": "ralph_stage_md_artifact",
    "ralph_submit_plan_sections": "ralph_stage_md_artifact",
    "ralph_finalize_plan": "ralph_finalize_md_artifact",
    "ralph_get_plan_draft": "ralph_get_md_draft",
    "ralph_discard_plan_draft": "ralph_discard_md_draft",
    "ralph_validate_draft": "ralph_verify_md_artifact",
    "ralph_patch_step": "ralph_edit_md_artifact",
    "ralph_insert_plan_step": "ralph_edit_md_artifact",
    "ralph_replace_plan_step": "ralph_edit_md_artifact",
    "ralph_remove_plan_step": "ralph_edit_md_artifact",
    "ralph_move_plan_step": "ralph_edit_md_artifact",
    "ralph_edit_md_plan_step": "ralph_edit_md_artifact",
}


class _CapabilityChecker(Protocol):
    def __call__(self, capability: str, /) -> object: ...


def _is_capability_checker(value: object) -> TypeGuard[_CapabilityChecker]:
    return callable(value)


def _candidate_names(name: str) -> tuple[str, ...]:
    stripped = tuple(
        name[len(prefix) :] for prefix in _INVENTED_PREFIXES if name.startswith(prefix)
    )
    return (name, *stripped)


def _retired_replacement(name: str) -> str | None:
    for candidate in _candidate_names(name):
        replacement = _RETIRED_JSON_TOOL_REPLACEMENTS.get(candidate)
        if replacement is not None:
            return replacement
    return None


def _name_shown_by_client(name: str) -> str | None:
    prefix = connected_client_prefix()
    kept_by_client = bool(prefix) and _NAME_EVERY_CLIENT_KEEPS.fullmatch(name) is not None
    return f"{prefix}{name}" if name in RalphToolName or kept_by_client else None


def _name_in_errors(name: str) -> str:
    return _name_shown_by_client(name) or name


class ToolBridge:
    __slots__ = ("_root", "_session", "_tools")

    def __init__(self, session: object | None = None) -> None:
        self._tools: dict[str, RegisteredTool] = {}
        self._session = session
        self._root: Path | None = None

    def register(self, metadata: ToolMetadata, handler: RegistrationHandler) -> None:
        name = metadata.definition.name
        if name in self._tools:
            raise ToolRegistrationError(f"Tool '{name}' is already registered")
        self._tools[name] = RegisteredTool(metadata=metadata, handler=handler)

    def register_spec(self, spec: ToolSpec, *, session: object, workspace: object) -> None:
        root = attr_or_none(workspace, "root")
        self._root = root if isinstance(root, Path) else None
        self.register(
            spec.metadata,
            LazyToolHandler(
                module_name=spec.module_name,
                handler_name=spec.handler_name,
                session=session,
                workspace=workspace,
            ),
        )

    def has_tool(self, name: str) -> bool:
        return name in self._tools

    def get(self, name: str) -> RegisteredTool:
        try:
            return self._tools[name]
        except KeyError as exc:
            raise ToolDispatchError(self._unknown_tool_message(name)) from exc

    def _unknown_tool_message(self, name: str) -> str:
        prefix = connected_client_prefix()
        base = f"Tool '{prefix}{name}' is not registered"
        replacement = _retired_replacement(name)
        if replacement is not None:
            return (
                f"{base}: it was removed in the markdown artifact migration. "
                f"Call '{prefix}{replacement}' instead."
            )
        suggestion = self._suggest_registered_name(name)
        suggested = _name_shown_by_client(suggestion) if suggestion else None
        hint = f" Did you mean '{suggested}'?" if suggested else ""
        shown = [_name_shown_by_client(tool) for tool in sorted(self._tools)]
        listed = [tool for tool in shown if tool is not None]
        if len(listed) < len(shown):
            listed.append(f"and {len(shown) - len(listed)} more under the name in your tool list")
        available = ", ".join(listed) or "(none)"
        return f"{base}.{hint} Do not retry the same name. Available tools: {available}"

    def _suggest_registered_name(self, name: str) -> str | None:
        for candidate in _candidate_names(name)[1:]:
            if candidate in self._tools:
                return candidate
        return None

    def list_metadata(self) -> list[ToolMetadata]:
        return [
            tool.metadata for tool in self._tools.values() if self._is_tool_allowed(tool.metadata)
        ]

    def list_definitions(self) -> list[ToolDefinition]:
        return [
            tool.metadata.definition
            for tool in self._tools.values()
            if self._is_tool_allowed(tool.metadata)
        ]

    def dispatch(
        self,
        name: str,
        params: JsonObject | None = None,
        *,
        host_session: object | None = None,
        workspace: object | None = None,
    ) -> object:
        tool = self.get(name)
        session = host_session or self._session
        if not self._is_tool_allowed(tool.metadata, session=session):
            capability = tool.metadata.required_capability
            raise ToolDispatchError(
                f"Tool '{_name_in_errors(name)}' requires capability '{capability}'"
            )
        tool_params = dict(params or {})
        if tool.metadata.required_capability == McpCapability.UPSTREAM_TOOL_USE:
            return self._run(tool, tool_params, host_session, workspace)
        tool_params, note = with_schema_names(
            name, tool.metadata.definition.input_schema, tool_params, self._root
        )
        result = self._run(tool, tool_params, host_session, workspace)
        if note is None or not isinstance(result, ToolResult):
            return result
        return replace(result, content=[*result.content, ToolContent.text_content(note)])

    def _run(
        self,
        tool: RegisteredTool,
        tool_params: JsonObject,
        host_session: object | None,
        workspace: object | None,
    ) -> object:
        name = tool.metadata.definition.name
        try:
            return tool.handler(host_session, workspace, tool_params)
        except ToolBridgeError:
            raise
        except (InvalidParamsError, CapabilityDeniedError):
            raise
        except ToolError as exc:
            return ToolResult(
                content=[ToolContent.text_content(str(exc))],
                is_error=True,
            )
        except sqlite3.Error as exc:
            return self._dispatch_after_index_error(tool, host_session, workspace, tool_params, exc)
        except Exception as exc:
            raise ToolDispatchError(f"Tool '{_name_in_errors(name)}' failed: {exc}") from exc

    def _dispatch_after_index_error(
        self,
        tool: RegisteredTool,
        host_session: object | None,
        workspace: object | None,
        tool_params: JsonObject,
        error: sqlite3.Error,
    ) -> object:
        name = tool.metadata.definition.name
        failure = ToolDispatchError(f"Tool '{_name_in_errors(name)}' failed: {error}")
        store = attr_or_none(attr_or_none(self._session, "explore_index"), "store")
        if index_is_bypassed() or not isinstance(store, ExploreStore):
            raise failure from error
        report_index_error(store, error)
        if tool.metadata.required_capability not in _INDEX_READING_CAPABILITIES:
            raise failure from error
        with index_bypassed():
            return self._run(tool, tool_params, host_session, workspace)

    def _is_tool_allowed(self, metadata: ToolMetadata, session: object | None = None) -> bool:
        effective_session = session or self._session
        if effective_session is None:
            return True

        checker_obj = attr_or_none(effective_session, "check_capability")
        if not _is_capability_checker(checker_obj):
            return True
        checker = cast("Callable[[object], object]", checker_obj)
        return _is_approved(checker(metadata.required_capability))
