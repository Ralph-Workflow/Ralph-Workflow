from __future__ import annotations

from ralph.mcp.protocol._mcp_capability import McpCapability
from ralph.mcp.tools.bridge._spec_helpers import _metadata
from ralph.mcp.tools.bridge._tool_spec import ToolSpec
from ralph.mcp.tools.names import (
    DIRECTORY_TREE_TOOL,
    GREP_FILES_TOOL,
    LIST_DIRECTORY_RECURSIVE_TOOL,
    LIST_DIRECTORY_TOOL,
    SEARCH_FILES_TOOL,
)


def file_list_specs() -> list[ToolSpec]:
    return [
        ToolSpec(
            metadata=_metadata(
                name=LIST_DIRECTORY_TOOL,
                description=(
                    "List entries in a directory. Required param: path (string). "
                    "Optional params: recursive (boolean, default false), "
                    "view ('raw'|'compact'|'ranked'|'outline', default 'raw'), "
                    "include_counts (bool), include_symbols (bool), "
                    "changed_only (bool), limit_children (integer), "
                    "use_index ('auto'|'always'|'never', default 'auto'). "
                    "Returns an array of entries, each with type ('file' or 'dir'), "
                    "name, and relative path. Indexed views add counts/symbols when "
                    "requested; raw+never preserve legacy behavior. "
                    'Example: {"path": "ralph-workflow/ralph", "view": "outline"}.'
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": (
                                "Directory path as a string, relative or absolute inside the "
                                "workspace (example values: '.', 'ralph', "
                                "'ralph-workflow/ralph/mcp')."
                            ),
                        },
                        "recursive": {
                            "type": "boolean",
                            "description": (
                                "Whether to list subdirectories recursively as a boolean "
                                "(example values: false, true)."
                            ),
                            "default": False,
                        },
                        "view": {
                            "type": "string",
                            "enum": ["raw", "compact", "ranked", "outline"],
                            "description": (
                                "Listing view. ``raw`` is the legacy shape; "
                                "``compact`` includes counts; ``ranked`` ranks by "
                                "symbol count; ``outline`` includes top-level "
                                "symbols/headings."
                            ),
                            "default": "raw",
                        },
                        "include_counts": {
                            "type": "boolean",
                            "description": "Include symbol counts per file; null means not known.",
                            "default": False,
                        },
                        "include_symbols": {
                            "type": "boolean",
                            "description": "Include symbols/headings per file; null means not known.",
                            "default": False,
                        },
                        "changed_only": {
                            "type": "boolean",
                            "description": "Keep only changed files and directories with changes.",
                            "default": False,
                        },
                        "limit_children": {
                            "type": "integer",
                            "description": "Cap the number of entries returned.",
                            "default": 100,
                            "minimum": 1,
                        },
                        "use_index": {
                            "type": "string",
                            "enum": ["auto", "always", "never"],
                            "description": (
                                "Indexed selector. ``auto`` uses the index when "
                                "available and falls back to live listing; "
                                "``always`` fails closed when counts/symbols "
                                "cannot be supplied; ``never`` preserves legacy."
                            ),
                            "default": "auto",
                        },
                    },
                    "required": ["path"],
                },
                required_capability=McpCapability.WORKSPACE_READ.value,
            ),
            module_name="ralph.mcp.tools.workspace",
            handler_name="handle_list_directory",
        ),
        ToolSpec(
            metadata=_metadata(
                name=SEARCH_FILES_TOOL,
                description=(
                    "Search for files matching a true glob pattern within a directory. "
                    "Required: pattern (string, glob style). "
                    "Optional: path (a directory, default the whole workspace), "
                    "exclude (list of glob patterns), include_ignored, limit (default 1000). "
                    "Returns JSON with pattern, base, matches array, and truncated flag. "
                    "A path that does not exist is an error. "
                    "Files excluded by .gitignore are not searched; set include_ignored=true to "
                    "search them too, or pass an ignored folder as path. "
                    "Supports *, ?, ** (any depth), [abc] and {a,b}; a pattern without ** applies "
                    "at any depth. "
                    'Example: {"pattern": "**/*.py", "path": "."} matches Python files recursively.'
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "pattern": {
                            "type": "string",
                            "description": (
                                "Glob pattern as a string to match file names "
                                "(example values: '*.py', '**/*.md', 'test_*.py', "
                                "'config/*.toml', '**/*.{py,md}')."
                            ),
                        },
                        "path": {
                            "type": "string",
                            "description": (
                                "Directory path as a string to search inside, relative or "
                                "absolute inside the workspace; default the whole workspace "
                                "(example values: '.', 'ralph', 'tests')."
                            ),
                        },
                        "exclude": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "List of glob patterns to exclude from results, such as '*.{png,svg}'.",
                        },
                        "include_ignored": {
                            "type": "boolean",
                            "description": "Also search files excluded by .gitignore; slower (default False).",
                            "default": False,
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum number of results to return (default 1000).",
                            "default": 1000,
                        },
                        "ranked": {
                            "type": "boolean",
                            "description": (
                                "Rank matched paths by deterministic score "
                                "components (path basename, role, "
                                "git-changed, generated-penalty, and indexed "
                                "symbol/graph bonuses when the explore index "
                                "has them)."
                            ),
                            "default": False,
                        },
                        "role": {
                            "type": "string",
                            "enum": ["source", "test", "docs", "config", "generated", "any"],
                            "description": (
                                "Restrict matches by path role heuristic. "
                                "'source' keeps .py/.md/.json/.yaml/.toml; "
                                "'test' keeps tests/. The 'any' value disables "
                                "the filter."
                            ),
                            "default": "any",
                        },
                        "contains_symbol": {
                            "type": "string",
                            "description": (
                                "Keep only the files that define this symbol. "
                                "When the index cannot tell (not built, stale, "
                                "or another language than Python or Markdown), "
                                "the files that contain the name are returned "
                                "and contains_symbol_note says why."
                            ),
                        },
                        "changed_only": {
                            "type": "boolean",
                            "description": (
                                "Restrict matches to paths that git reports as "
                                "changed or untracked, plus paths changed "
                                "through these tools since the last indexing."
                            ),
                            "default": False,
                        },
                        "return_evidence_ids": {
                            "type": "boolean",
                            "description": ("Attach evidence_id handles to matched paths."),
                            "default": False,
                        },
                    },
                    "required": ["pattern"],
                },
                required_capability=McpCapability.WORKSPACE_READ.value,
            ),
            module_name="ralph.mcp.tools.workspace",
            handler_name="handle_search_files",
        ),
        ToolSpec(
            metadata=_metadata(
                name=GREP_FILES_TOOL,
                description=(
                    "Search file contents with a regex or literal text. Required: pattern. "
                    "Optional: path (a file or directory, or a list of them; default the whole workspace), regex, "
                    "case_sensitive, "
                    "whole_word, include/exclude (globs), include_ignored, context_before, "
                    "context_after, limit, max_file_bytes. Returns text: a summary line, then per "
                    "file its path and one 'line:text' row per match ('line-text' for context). "
                    "Files excluded by .gitignore, version-control metadata and binary files "
                    "are left out; set include_ignored=true to search ignored files too. So are "
                    "files larger than max_file_bytes (5 MB) unless path names the file. "
                    "A summary that starts with TRUNCATED says how to narrow the search. "
                    "If some of the listed paths do not exist, the others are searched and a "
                    "first line that starts with NOT SEARCHED names the missing ones. "
                    'Example: {"pattern": "def main", "path": "src", "include": ["*.py"]}.'
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "pattern": {
                            "type": "string",
                            "description": ("Search pattern (regex if regex=True, else literal)."),
                        },
                        "path": {
                            "oneOf": [
                                {"type": "string"},
                                {"type": "array", "items": {"type": "string"}},
                            ],
                            "description": (
                                "Existing file or directory to search, or a list of them "
                                'such as ["src", "README.md"]; default the whole workspace.'
                            ),
                        },
                        "regex": {
                            "type": "boolean",
                            "description": "Treat pattern as regex (default True).",
                            "default": True,
                        },
                        "case_sensitive": {
                            "type": "boolean",
                            "description": "Case sensitive search (default True).",
                            "default": True,
                        },
                        "whole_word": {
                            "type": "boolean",
                            "description": "Match whole words only (default False).",
                            "default": False,
                        },
                        "include": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Search only files that match one of these globs, such as 'src/**/*.{ts,tsx}'.",
                        },
                        "exclude": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Leave out files that match one of these globs, such as '*.{png,svg}'.",
                        },
                        "include_ignored": {
                            "type": "boolean",
                            "description": "Also search files excluded by .gitignore (default False).",
                            "default": False,
                        },
                        "context_before": {
                            "type": "integer",
                            "description": "Number of context lines before each match (default 0).",
                            "default": 0,
                        },
                        "context_after": {
                            "type": "integer",
                            "description": "Number of context lines after each match (default 0).",
                            "default": 0,
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum matches to return (default 1000).",
                            "default": 1000,
                        },
                        "max_file_bytes": {
                            "type": "integer",
                            "description": "Skip files larger than this (default 5_000_000).",
                            "default": 5000000,
                        },
                    },
                    "required": ["pattern"],
                },
                required_capability=McpCapability.WORKSPACE_READ.value,
            ),
            module_name="ralph.mcp.tools.workspace",
            handler_name="handle_grep_files",
        ),
        ToolSpec(
            metadata=_metadata(
                name=LIST_DIRECTORY_RECURSIVE_TOOL,
                description=(
                    "List all files and directories recursively starting from path. "
                    "Required param: path (string). Returns a flat array of all entries "
                    "with their full paths. Folders and files excluded by .gitignore are named "
                    "but not listed; pass such a folder as path to list it. "
                    'Example: {"path": "ralph"} returns all files and folders under ralph/.'
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": (
                                "Root directory path as a string for recursive listing, "
                                "relative or absolute inside the workspace "
                                "(example values: 'ralph', '.', 'src')."
                            ),
                        },
                    },
                    "required": ["path"],
                },
                required_capability=McpCapability.WORKSPACE_READ.value,
            ),
            module_name="ralph.mcp.tools.workspace",
            handler_name="handle_list_directory_recursive",
        ),
        ToolSpec(
            metadata=_metadata(
                name=DIRECTORY_TREE_TOOL,
                description=(
                    "Return a structured JSON directory tree. Required param: path (string). "
                    "Folders and files excluded by .gitignore are named but not listed; pass such "
                    "a folder as path to list it. "
                    "Optional params: max_depth (integer, unlimited if None), "
                    "exclude_patterns (list of glob patterns to exclude), "
                    "view ('raw'|'compact'|'ranked'|'outline', default 'raw'), "
                    "include_counts (bool), include_symbols (bool), "
                    "changed_only (bool, default false), limit_children (integer), "
                    "use_index ('auto'|'always'|'never'). "
                    "Indexed views surface symbol counts and headings; raw + never "
                    "preserve the legacy tree shape. "
                    'Example: {"path": ".", "max_depth": 2, "view": "ranked"}.'
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": (
                                "Root directory path as a string for tree view, relative or "
                                "absolute inside the workspace "
                                "(example values: '.', 'ralph', 'src')."
                            ),
                        },
                        "max_depth": {
                            "type": "integer",
                            "description": "Maximum depth to recurse to (None = unlimited).",
                        },
                        "exclude_patterns": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Glob patterns to exclude from the tree, such as '{build,dist}'.",
                        },
                        "view": {
                            "type": "string",
                            "enum": ["raw", "compact", "ranked", "outline"],
                            "description": (
                                "Tree view. ``raw`` is the legacy shape; ``compact`` "
                                "adds counts; ``ranked`` ranks by symbol count; "
                                "``outline`` includes headings/symbols."
                            ),
                            "default": "raw",
                        },
                        "include_counts": {
                            "type": "boolean",
                            "description": "Include symbol counts per file; null means not known.",
                            "default": False,
                        },
                        "include_symbols": {
                            "type": "boolean",
                            "description": "Include symbols/headings per file; null means not known.",
                            "default": False,
                        },
                        "changed_only": {
                            "type": "boolean",
                            "description": (
                                "Filter the tree to subtrees that contain at least one "
                                "changed descendant. ``use_index='never'`` "
                                "disables the filter. ``use_index='always'`` fails "
                                "closed with reason 'no_explore_index_handle' when no "
                                "index is attached."
                            ),
                            "default": False,
                        },
                        "limit_children": {
                            "type": "integer",
                            "description": "Cap entries per directory.",
                            "default": 100,
                            "minimum": 1,
                        },
                        "use_index": {
                            "type": "string",
                            "enum": ["auto", "always", "never"],
                            "description": ("Indexed selector for outline/counts metadata."),
                            "default": "auto",
                        },
                    },
                    "required": ["path"],
                },
                required_capability=McpCapability.WORKSPACE_READ.value,
            ),
            module_name="ralph.mcp.tools.workspace",
            handler_name="handle_directory_tree",
        ),
    ]
