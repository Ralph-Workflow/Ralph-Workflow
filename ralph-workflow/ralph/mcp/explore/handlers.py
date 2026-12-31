from __future__ import annotations

import contextlib
import json
import logging
import os
import sqlite3
import threading
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, TypeGuard

from ralph._typed_attrs import attr_or_none
from ralph.mcp.explore._schema_mismatch_error import ExploreSchemaMismatchError
from ralph.mcp.explore.index_guard import (
    announce_empty_index,
    index_is_bypassed,
    repair_index,
    suggests_damage,
    warn_index_unusable,
)
from ralph.mcp.explore.pipeline import (
    ReindexOptions,
)
from ralph.mcp.explore.store import (
    DEFAULT_INDEX_DB,
    DEFAULT_INDEX_ROOT,
    ExploreStore,
    row_str,
)
from ralph.mcp.tools.client_tool_names import name_tools_for_connected_client
from ralph.mcp.tools.coordination import (
    InvalidParamsError,
    ToolContent,
    ToolResult,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


logger = logging.getLogger(__name__)


@dataclass
class ExploreIndex:
    workspace_root: Path
    index_root: Path
    store: ExploreStore
    last_refresh_kind: str = "none"
    cold_index_required: bool = False
    generation: int = 0
    last_job_status: str | None = None
    reindex_in_progress: bool = False
    staleness_block_cache: tuple[tuple[int, int, float | None, int], dict[str, object]] | None = (
        None
    )

    @property
    def index_dir(self) -> Path:
        return self.index_root

    def mark_dirty(
        self, paths: Sequence[str], *, source_tool: str, reason: str = "mutated"
    ) -> None:
        for path in paths:
            self.store.mark_dirty(path, reason=reason, source_tool=source_tool)

    def index_storage_bytes(self) -> int:
        return self.store.index_storage_bytes()

    def build_options(self, *, timeout_ms: int) -> ReindexOptions:
        return ReindexOptions(mode="changed", timeout_ms=timeout_ms)


def _resolve_index_dir(workspace_root: Path) -> Path:
    return Path(workspace_root) / DEFAULT_INDEX_ROOT


def open_explore_index(workspace_root: Path) -> ExploreIndex | None:
    index_dir = _resolve_index_dir(Path(workspace_root).resolve())
    index_file = index_dir / DEFAULT_INDEX_DB
    try:
        if os.access(index_file, os.R_OK) and not os.access(index_file, os.W_OK):
            raise PermissionError("the file is read-only")
        was_empty = index_file.is_file() and index_file.stat().st_size == 0
        try:
            handle = build_explore_index(workspace_root)
        except (sqlite3.DatabaseError, ExploreSchemaMismatchError) as exc:
            if not suggests_damage(exc) or not repair_index(index_dir, exc):
                raise
            return build_explore_index(workspace_root)
    except (sqlite3.Error, OSError, RuntimeError, ValueError) as exc:
        warn_index_unusable(index_dir, exc)
        return None
    if was_empty:
        announce_empty_index(index_dir)
    return handle


def build_explore_index(workspace_root: Path) -> ExploreIndex:
    workspace_root = Path(workspace_root).resolve()
    index_root = _resolve_index_dir(workspace_root)
    store = ExploreStore(index_root)
    try:
        return _index_from_store(store, workspace_root, index_root)
    except BaseException:
        store.close()
        raise


def _index_from_store(store: ExploreStore, workspace_root: Path, index_root: Path) -> ExploreIndex:
    from ralph.mcp.explore.pipeline import EXTRACTOR_VERSION
    from ralph.mcp.explore.pipeline import EXTRACTOR_VERSION as STRUCTURE_EXTRACTOR_VERSION

    raw = store.get_setting("current_generation") or "0"
    try:
        generation = int(raw)
    except ValueError:
        generation = 0
    persisted_extractor = store.get_setting("extractor_version")
    persisted_structure = store.get_setting("structure_extractor_version")
    if persisted_extractor is not None and persisted_extractor != EXTRACTOR_VERSION:
        raise ExploreSchemaMismatchError(
            f"explore extractor version {persisted_extractor!r} is not the "
            f"supported {EXTRACTOR_VERSION!r}; rebuild required"
        )
    if persisted_structure is not None and persisted_structure != STRUCTURE_EXTRACTOR_VERSION:
        with contextlib.suppress(sqlite3.Error, OSError, RuntimeError):
            store._conn.execute("DELETE FROM spans")
            store._conn.execute("DELETE FROM symbols")
            store._conn.execute("DELETE FROM edges")
            store._conn.commit()
    latest_row: sqlite3.Row | None = store.latest_job()
    raw_status: object = row_str(latest_row, "status") if latest_row is not None else ""
    last_status: str | None
    if raw_status == "":
        last_status = None
    elif isinstance(raw_status, str):
        last_status = raw_status
    else:
        last_status = str(raw_status)
    return ExploreIndex(
        workspace_root=workspace_root,
        index_root=index_root,
        store=store,
        generation=generation,
        last_job_status=last_status,
    )


def _resolve_explore_index(session: object) -> ExploreIndex | None:
    if index_is_bypassed():
        return None
    handle = attr_or_none(session, "explore_index")
    return handle if _is_attached_index(handle) else None


def _index_unavailable_result(alternative: str) -> ToolResult:
    payload = {
        "status": "index_unavailable",
        "reason": "The search index cannot be opened in this session.",
        "next": name_tools_for_connected_client(alternative),
    }
    return ToolResult(
        content=[ToolContent.text_content(json.dumps(payload))],
        is_error=True,
    )


def _is_attached_index(value: object) -> TypeGuard[ExploreIndex]:
    return value is not None


def _gitignore_coverage(workspace_root: Path) -> bool:
    gitignore = Path(workspace_root) / ".gitignore"
    if not gitignore.is_file():
        return False
    try:
        text = gitignore.read_text(encoding="utf-8")
    except OSError:
        return False
    stripped_lines = {line.strip() for line in text.splitlines()}
    if ".agent/ralph-explore/" in stripped_lines:
        return True
    return ".agent/" in stripped_lines or ".agent" in stripped_lines or "/.agent/" in stripped_lines


def _new_cancel_token() -> str:
    return uuid.uuid4().hex


def _arm_cancel_flag(
    registry: dict[str, bool],
    lock: threading.Lock,
    token: str,
    initial: object,
) -> Callable[[], bool]:
    with lock:
        registry[token] = bool(initial)

    def _is_set() -> bool:
        with lock:
            return bool(registry.get(token, False))

    return _is_set


def _disarm_cancel_flag(
    registry: dict[str, bool],
    lock: threading.Lock,
    token: str,
) -> None:
    with lock:
        registry.pop(token, None)


def _int_param(params: dict[str, object], key: str, default: int) -> int:
    raw: object = params.get(key, default)
    if isinstance(raw, bool):
        return default
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        try:
            return int(raw)
        except ValueError:
            return default
    return default


def _strict_int_param(
    params: dict[str, object],
    key: str,
    *,
    default: int,
    min_value: int,
    max_value: int,
) -> int:
    if key not in params:
        value = default
    else:
        raw: object = params[key]
        if isinstance(raw, bool):
            raise InvalidParamsError(f"{key} must be an integer in [{min_value}, {max_value}]")
        if isinstance(raw, int):
            value = raw
        elif isinstance(raw, str):
            try:
                value = int(raw)
            except ValueError as exc:
                raise InvalidParamsError(
                    f"{key} must be an integer in [{min_value}, {max_value}]; got {raw!r}"
                ) from exc
        elif isinstance(raw, float):
            if not raw.is_integer():
                raise InvalidParamsError(f"{key} must be an integer in [{min_value}, {max_value}]")
            value = int(raw)
        else:
            raise InvalidParamsError(f"{key} must be an integer in [{min_value}, {max_value}]")
    if value < min_value or value > max_value:
        raise InvalidParamsError(
            f"{key} must be an integer in [{min_value}, {max_value}]; got {value}"
        )
    return value


__all__ = [
    "DEFAULT_INDEX_ROOT",
    "ExploreIndex",
    "_arm_cancel_flag",
    "_disarm_cancel_flag",
    "_gitignore_coverage",
    "_index_unavailable_result",
    "_int_param",
    "_new_cancel_token",
    "_resolve_explore_index",
    "_resolve_index_dir",
    "_strict_int_param",
    "build_explore_index",
    "open_explore_index",
]


_LAZY_REEXPORTS: Mapping[str, str] = MappingProxyType(
    {
        "graph_module": "ralph.mcp.explore.graph",
        "_GRAPH_CANCEL_FLAGS": "ralph.mcp.explore._handlers_graph",
        "_GRAPH_CANCEL_LOCK": "ralph.mcp.explore._handlers_graph",
        "_graph_edge_to_dict": "ralph.mcp.explore._handlers_graph",
        "_graph_node_to_dict": "ralph.mcp.explore._handlers_graph",
        "_graph_result_to_dict": "ralph.mcp.explore._handlers_graph",
        "handle_ralph_graph": "ralph.mcp.explore._handlers_graph",
        "_build_disabled_status_payload": "ralph.mcp.explore._handlers_index_status",
        "_build_status_payload": "ralph.mcp.explore._handlers_index_status",
        "_gitignore_child_rule_present": "ralph.mcp.explore._handlers_index_status",
        "_gitignore_coverage": "ralph.mcp.explore._handlers_index_status",
        "_gitignore_repair_payload": "ralph.mcp.explore._handlers_index_status",
        "handle_ralph_index_status": "ralph.mcp.explore._handlers_index_status",
        "_REINDEX_CANCEL_FLAGS": "ralph.mcp.explore._handlers_reindex",
        "_REINDEX_CANCEL_LOCK": "ralph.mcp.explore._handlers_reindex",
        "_build_reindex_payload": "ralph.mcp.explore._handlers_reindex",
        "handle_ralph_reindex": "ralph.mcp.explore._handlers_reindex",
    }
)


def __getattr__(name: str) -> object:
    if name in _LAZY_REEXPORTS:
        import importlib
        import sys

        sub_module = importlib.import_module(_LAZY_REEXPORTS[name])
        if name == "graph_module":
            value: object = sub_module
        else:
            value = getattr(sub_module, name)
        setattr(sys.modules[__name__], name, value)
        return value
    raise AttributeError(f"module 'ralph.mcp.explore.handlers' has no attribute {name!r}")


def __dir__() -> list[str]:
    module_globals: dict[str, str] = globals()
    eagerly_defined_names: list[str] = list(module_globals)
    lazy_rexport_names: list[str] = list(_LAZY_REEXPORTS.keys())
    return sorted(set(eagerly_defined_names) | set(lazy_rexport_names))
