from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Sequence

RALPH_MCP_SERVER_NAME = "ralph"


class RalphToolName(StrEnum):
    READ_FILE = "read_file"
    WRITE_FILE = "write_file"
    LIST_DIRECTORY = "list_directory"
    LIST_DIRECTORY_RECURSIVE = "list_directory_recursive"
    DIRECTORY_TREE = "directory_tree"
    SEARCH_FILES = "search_files"
    READ_MULTIPLE_FILES = "read_multiple_files"
    STAT_PATH = "stat_path"
    LIST_ALLOWED_ROOTS = "list_allowed_roots"
    GREP_FILES = "grep_files"
    EDIT_FILE = "edit_file"
    APPEND_FILE = "append_file"
    CREATE_DIRECTORY = "create_directory"
    MOVE_FILE = "move_file"
    COPY_FILE = "copy_file"
    DELETE_PATH = "delete_path"
    GIT_STATUS = "git_status"
    GIT_DIFF = "git_diff"
    GIT_LOG = "git_log"
    GIT_SHOW = "git_show"
    EXEC = "exec"
    UNSAFE_EXEC = "unsafe_exec"
    RAW_EXEC = "raw_exec"
    EXEC_WAIT = "exec_wait"
    EXEC_CANCEL = "exec_cancel"
    SUBMIT_MD_ARTIFACT = "ralph_submit_md_artifact"
    VERIFY_MD_ARTIFACT = "ralph_verify_md_artifact"
    STAGE_MD_ARTIFACT = "ralph_stage_md_artifact"
    EDIT_MD_ARTIFACT = "ralph_edit_md_artifact"
    GET_MD_DRAFT = "ralph_get_md_draft"
    DISCARD_MD_DRAFT = "ralph_discard_md_draft"
    FINALIZE_MD_ARTIFACT = "ralph_finalize_md_artifact"
    REPORT_PROGRESS = "report_progress"
    DECLARE_COMPLETE = "declare_complete"
    COORDINATE = "coordinate"
    READ_ENV = "read_env"
    WEB_SEARCH = "web_search"
    VISIT_URL = "visit_url"
    DOWNLOAD_URL = "download_url"
    READ_IMAGE = "read_image"
    READ_MEDIA = "read_media"
    MEDIA_CAPTURE = "media_capture"
    RALPH_INDEX_STATUS = "ralph_index_status"
    RALPH_REINDEX = "ralph_reindex"
    RALPH_GRAPH = "ralph_graph"

    def with_prefix(self, *, tool_name_prefix: str = "") -> str:
        return f"{tool_name_prefix}{self}" if tool_name_prefix else self.value

    def as_claude_alias(self, *, server_name: str = RALPH_MCP_SERVER_NAME) -> str:
        return f"mcp__{server_name}__{self}"

    def prompt_aliases(self, *, tool_name_prefix: str = "") -> tuple[str, ...]:
        return (self.with_prefix(tool_name_prefix=tool_name_prefix),)

    def prompt_reference(self, *, tool_name_prefix: str = "") -> str:
        return f"`{self.prompt_aliases(tool_name_prefix=tool_name_prefix)[0]}`"


READ_FILE_TOOL = RalphToolName.READ_FILE
WRITE_FILE_TOOL = RalphToolName.WRITE_FILE
LIST_DIRECTORY_TOOL = RalphToolName.LIST_DIRECTORY
LIST_DIRECTORY_RECURSIVE_TOOL = RalphToolName.LIST_DIRECTORY_RECURSIVE
DIRECTORY_TREE_TOOL = RalphToolName.DIRECTORY_TREE
SEARCH_FILES_TOOL = RalphToolName.SEARCH_FILES
READ_MULTIPLE_FILES_TOOL = RalphToolName.READ_MULTIPLE_FILES
STAT_PATH_TOOL = RalphToolName.STAT_PATH
LIST_ALLOWED_ROOTS_TOOL = RalphToolName.LIST_ALLOWED_ROOTS
GREP_FILES_TOOL = RalphToolName.GREP_FILES
EDIT_FILE_TOOL = RalphToolName.EDIT_FILE
APPEND_FILE_TOOL = RalphToolName.APPEND_FILE
CREATE_DIRECTORY_TOOL = RalphToolName.CREATE_DIRECTORY
MOVE_FILE_TOOL = RalphToolName.MOVE_FILE
COPY_FILE_TOOL = RalphToolName.COPY_FILE
DELETE_PATH_TOOL = RalphToolName.DELETE_PATH
GIT_STATUS_TOOL = RalphToolName.GIT_STATUS
GIT_DIFF_TOOL = RalphToolName.GIT_DIFF
GIT_LOG_TOOL = RalphToolName.GIT_LOG
GIT_SHOW_TOOL = RalphToolName.GIT_SHOW
EXEC_TOOL = RalphToolName.EXEC
UNSAFE_EXEC_TOOL = RalphToolName.UNSAFE_EXEC
RAW_EXEC_TOOL = RalphToolName.RAW_EXEC
EXEC_WAIT_TOOL = RalphToolName.EXEC_WAIT
EXEC_CANCEL_TOOL = RalphToolName.EXEC_CANCEL
SUBMIT_MD_ARTIFACT_TOOL = RalphToolName.SUBMIT_MD_ARTIFACT
VERIFY_MD_ARTIFACT_TOOL = RalphToolName.VERIFY_MD_ARTIFACT
STAGE_MD_ARTIFACT_TOOL = RalphToolName.STAGE_MD_ARTIFACT
EDIT_MD_ARTIFACT_TOOL = RalphToolName.EDIT_MD_ARTIFACT
GET_MD_DRAFT_TOOL = RalphToolName.GET_MD_DRAFT
DISCARD_MD_DRAFT_TOOL = RalphToolName.DISCARD_MD_DRAFT
FINALIZE_MD_ARTIFACT_TOOL = RalphToolName.FINALIZE_MD_ARTIFACT
REPORT_PROGRESS_TOOL = RalphToolName.REPORT_PROGRESS
DECLARE_COMPLETE_TOOL = RalphToolName.DECLARE_COMPLETE
CALLER_MARK: Final = "ralph_caller"
RUNNING_SUBAGENTS_MARK: Final = "ralph_running_subagents"
PHASE_ENDING_TOOLS: Final[tuple[str, ...]] = (
    str(SUBMIT_MD_ARTIFACT_TOOL),
    str(FINALIZE_MD_ARTIFACT_TOOL),
    str(DISCARD_MD_DRAFT_TOOL),
    str(DECLARE_COMPLETE_TOOL),
)
COORDINATE_TOOL = RalphToolName.COORDINATE
READ_ENV_TOOL = RalphToolName.READ_ENV
WEB_SEARCH_TOOL = RalphToolName.WEB_SEARCH
VISIT_URL_TOOL = RalphToolName.VISIT_URL
DOWNLOAD_URL_TOOL = RalphToolName.DOWNLOAD_URL
READ_IMAGE_TOOL = RalphToolName.READ_IMAGE
READ_MEDIA_TOOL = RalphToolName.READ_MEDIA
MEDIA_CAPTURE_TOOL = RalphToolName.MEDIA_CAPTURE
RALPH_INDEX_STATUS_TOOL = RalphToolName.RALPH_INDEX_STATUS
RALPH_REINDEX_TOOL = RalphToolName.RALPH_REINDEX
RALPH_GRAPH_TOOL = RalphToolName.RALPH_GRAPH

WORKSPACE_READ_TOOLS: tuple[str, ...] = (
    READ_FILE_TOOL,
    LIST_DIRECTORY_TOOL,
    LIST_DIRECTORY_RECURSIVE_TOOL,
    DIRECTORY_TREE_TOOL,
    SEARCH_FILES_TOOL,
    READ_MULTIPLE_FILES_TOOL,
    STAT_PATH_TOOL,
    LIST_ALLOWED_ROOTS_TOOL,
    GREP_FILES_TOOL,
)
WORKSPACE_EDIT_TOOLS: tuple[str, ...] = (
    EDIT_FILE_TOOL,
    APPEND_FILE_TOOL,
    CREATE_DIRECTORY_TOOL,
    MOVE_FILE_TOOL,
    COPY_FILE_TOOL,
)
WORKSPACE_DELETE_TOOLS: tuple[str, ...] = (DELETE_PATH_TOOL,)
GIT_STATUS_READ_TOOLS: tuple[str, ...] = (GIT_STATUS_TOOL, GIT_LOG_TOOL, GIT_SHOW_TOOL)
GIT_DIFF_READ_TOOLS: tuple[str, ...] = (GIT_DIFF_TOOL,)
TRACKED_WRITE_TOOLS: tuple[str, ...] = (WRITE_FILE_TOOL,)
PROCESS_EXEC_TOOLS: tuple[str, ...] = (EXEC_TOOL,)
PROCESS_EXEC_UNBOUNDED_TOOLS: tuple[str, ...] = (UNSAFE_EXEC_TOOL, RAW_EXEC_TOOL)
ARTIFACT_SUBMIT_TOOLS: tuple[str, ...] = (
    SUBMIT_MD_ARTIFACT_TOOL,
    STAGE_MD_ARTIFACT_TOOL,
    EDIT_MD_ARTIFACT_TOOL,
    FINALIZE_MD_ARTIFACT_TOOL,
    DISCARD_MD_DRAFT_TOOL,
    DECLARE_COMPLETE_TOOL,
)
ARTIFACT_COORDINATE_TOOLS: tuple[str, ...] = (COORDINATE_TOOL,)
ARTIFACT_TOOLS: tuple[str, ...] = (*ARTIFACT_SUBMIT_TOOLS, *ARTIFACT_COORDINATE_TOOLS)
PLANNING_DRAFT_TOOLS: tuple[str, ...] = (
    VERIFY_MD_ARTIFACT_TOOL,
    GET_MD_DRAFT_TOOL,
)
PROGRESS_TOOLS: tuple[str, ...] = (REPORT_PROGRESS_TOOL,)
ENV_READ_TOOLS: tuple[str, ...] = (READ_ENV_TOOL,)
WEB_SEARCH_TOOLS: tuple[str, ...] = (WEB_SEARCH_TOOL,)
WEB_VISIT_TOOLS: tuple[str, ...] = (VISIT_URL_TOOL,)
WEB_DOWNLOAD_TOOLS: tuple[str, ...] = (DOWNLOAD_URL_TOOL,)
MEDIA_READ_TOOLS: tuple[str, ...] = (READ_IMAGE_TOOL, READ_MEDIA_TOOL)
MEDIA_CAPTURE_TOOLS: tuple[str, ...] = (MEDIA_CAPTURE_TOOL,)
EXPLORE_TOOLS: tuple[str, ...] = (RALPH_INDEX_STATUS_TOOL, RALPH_REINDEX_TOOL, RALPH_GRAPH_TOOL)

ALL_RALPH_TOOLS: tuple[str, ...] = tuple(str(member) for member in RalphToolName)

OPENCODE_NATIVE_TOOLS_TO_KEEP: tuple[str, ...] = (
    "skill",
    "task",
    "todowrite",
    "webfetch",
    "websearch",
)

CLAUDE_NATIVE_TOOLS_TO_KEEP: tuple[str, ...] = (
    "Agent",
    "Task",
    "TaskOutput",
    "TaskStop",
    "SendMessage",
    "Skill",
    "TodoWrite",
    "WebFetch",
    "WebSearch",
)

CODEX_NATIVE_FEATURE_OVERRIDES: tuple[tuple[str, str], ...] = (
    ("features.shell_tool", "true"),
    ("features.undo", "true"),
    ("features.apps", "true"),
)


def _coerce_tool_name(tool_name: str | RalphToolName) -> RalphToolName | None:
    if isinstance(tool_name, RalphToolName):
        return tool_name
    try:
        return RalphToolName(tool_name)
    except ValueError:
        return None


def prefix_tool_name(tool_name: str | RalphToolName, *, tool_name_prefix: str = "") -> str:
    coerced = _coerce_tool_name(tool_name)
    if coerced is not None:
        return coerced.with_prefix(tool_name_prefix=tool_name_prefix)
    return f"{tool_name_prefix}{tool_name}" if tool_name_prefix else tool_name


def prefix_tool_names(
    tool_names: Sequence[str | RalphToolName],
    *,
    tool_name_prefix: str = "",
) -> list[str]:
    return [
        prefix_tool_name(tool_name, tool_name_prefix=tool_name_prefix) for tool_name in tool_names
    ]


def claude_tool_name(
    tool_name: str | RalphToolName, *, server_name: str = RALPH_MCP_SERVER_NAME
) -> str:
    coerced = _coerce_tool_name(tool_name)
    if coerced is not None:
        return coerced.as_claude_alias(server_name=server_name)
    return f"mcp__{server_name}__{tool_name}"


def claude_tool_name_prefix(*, server_name: str = RALPH_MCP_SERVER_NAME) -> str:
    return f"mcp__{server_name}__"


def opencode_tool_name(
    tool_name: str | RalphToolName, *, server_name: str = RALPH_MCP_SERVER_NAME
) -> str:
    return f"{server_name}_{_coerce_tool_name(tool_name) or tool_name}"


def opencode_tool_name_prefix(*, server_name: str = RALPH_MCP_SERVER_NAME) -> str:
    return f"{server_name}_"


def cursor_tool_name_prefix(*, server_name: str = RALPH_MCP_SERVER_NAME) -> str:
    return f"{server_name}-"


def custom_proxy_tool_name(server_name: str, tool_name: str) -> str:
    return f"ralph_custom__{server_name}__{tool_name}"


def upstream_proxy_tool_name(server_name: str, tool_name: str) -> str:
    return f"ralph_upstream__{server_name}__{tool_name}"


def proxied_mcp_tool_name(
    server_name: str,
    tool_name: str,
    *,
    origin: str,
) -> str:
    if origin == "custom":
        return custom_proxy_tool_name(server_name, tool_name)
    return upstream_proxy_tool_name(server_name, tool_name)
