from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from ralph.checked_accessors import as_int, as_mapping, as_str_list, loads_json
from ralph.git._run_git_lock_recovery import git_subcommand
from ralph.git.exclude_file import exact_pattern

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

__all__ = [
    "HeldBack",
    "decode_held_back",
    "earlier_lines_are_missing",
    "encode_held_back",
    "holding_patterns",
    "holding_patterns_in",
    "lines_around_holding_patterns",
    "read_held_back",
    "read_sparse_file",
    "sparse_file_is_released",
    "sparse_file_of",
    "sparse_text_after_release",
    "state_file_of",
    "tree_config_for",
    "worktree_git_dir",
]

_VERSION: Final[int] = 1
_STATE_FILE: Final[str] = "ralph-held-back.json"
_EVERYTHING: Final[str] = "/*"
_KEEP_HELD_FILES: Final[tuple[str, ...]] = (
    "-c",
    "core.sparseCheckout=true",
    "-c",
    "core.sparseCheckoutCone=false",
    "-c",
    "sparse.expectFilesOutsideOfPatterns=true",
)
_TREE_MOVING: Final[frozenset[str]] = frozenset(
    {"checkout", "cherry-pick", "merge", "rebase", "reset", "stash", "switch"}
)
_CAN_NAME_PATHS: Final[frozenset[str]] = frozenset({"checkout", "reset"})


@dataclass(frozen=True)
class HeldBack:
    paths: tuple[str, ...]
    sparse_before: str | None
    sparse_released: str | None = None


def encode_held_back(state: HeldBack) -> str:
    fields: dict[str, object] = {
        "version": _VERSION,
        "paths": state.paths,
        "sparse_before": state.sparse_before,
        "sparse_released": state.sparse_released,
    }
    return json.dumps(fields)


def decode_held_back(raw: str | bytes) -> HeldBack:
    try:
        fields = as_mapping(loads_json(raw), field="held back state")
        version = as_int(fields.get("version"), field="version")
        if version != _VERSION:
            raise ValueError(f"version {version} is unknown")
        before = fields["sparse_before"]
        if before is not None and not isinstance(before, str):
            raise ValueError("sparse_before is no text")
        released = fields.get("sparse_released")
        if released is not None and not isinstance(released, str):
            raise ValueError("sparse_released is no text")
        return HeldBack(
            paths=tuple(as_str_list(fields.get("paths"), field="paths")),
            sparse_before=before,
            sparse_released=released,
        )
    except (KeyError, TypeError) as exc:
        raise ValueError(f"unexpected content: {exc}") from exc


def worktree_git_dir(root: Path) -> Path | None:
    marker = root / ".git"
    if marker.is_dir():
        return marker
    try:
        pointer = marker.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    prefix, separator, location = pointer.partition("gitdir: ")
    if prefix or not separator:
        return None
    return root / location


def state_file_of(root: Path) -> Path | None:
    git_dir = worktree_git_dir(root)
    return None if git_dir is None else git_dir / _STATE_FILE


def sparse_file_of(root: Path) -> Path | None:
    git_dir = worktree_git_dir(root)
    return None if git_dir is None else git_dir / "info" / "sparse-checkout"


def _read_bytes(source: Path | None) -> bytes | None:
    if source is None:
        return None
    try:
        return source.read_bytes()
    except FileNotFoundError:
        return None


def read_held_back(root: Path) -> HeldBack | None:
    raw = _read_bytes(state_file_of(root))
    return None if raw is None else decode_held_back(raw)


def read_sparse_file(root: Path) -> str | None:
    raw = _read_bytes(sparse_file_of(root))
    return None if raw is None else raw.decode("utf-8", errors="surrogateescape")


def _pattern_of(path: str) -> str:
    return f"!{exact_pattern(path)}"


def holding_patterns(paths: Sequence[str]) -> str:
    return "\n".join([_EVERYTHING, *(_pattern_of(path) for path in paths), ""])


def holding_patterns_in(text: str, paths: Sequence[str]) -> list[str]:
    lines = set(text.split("\n"))
    return [pattern for path in paths if (pattern := _pattern_of(path)) in lines]


def lines_around_holding_patterns(text: str, paths: Sequence[str]) -> tuple[str, str] | None:
    lines = text.split("\n")
    own = _own_line_numbers(lines, [_pattern_of(path) for path in paths])
    if own is None:
        return None
    start = min(own)
    above = "".join(f"{line}\n" for line in lines[:start])
    below = "\n".join(
        line for number, line in enumerate(lines) if number > start and number not in own
    )
    return above, below


def _own_line_numbers(lines: Sequence[str], patterns: Sequence[str]) -> frozenset[int] | None:
    block = [_EVERYTHING, *patterns]
    starts = [
        number for number in range(len(lines)) if list(lines[number : number + len(block)]) == block
    ]
    if starts:
        return frozenset(range(starts[0], starts[0] + len(block))) if len(starts) == 1 else None
    found = [number for number, line in enumerate(lines) if line in patterns]
    if not found or _EVERYTHING not in lines[: found[0]]:
        return None
    left = [lines[number] for number in found]
    if left != [pattern for pattern in patterns if pattern in left]:
        return None
    everything = max(number for number in range(found[0]) if lines[number] == _EVERYTHING)
    return frozenset({everything, *found})


def sparse_text_after_release(around: tuple[str, str], before: str | None) -> str | None:
    above, below = around
    if not above and not below:
        return before
    separator = "\n" if below and before and not before.endswith("\n") else ""
    return f"{above}{before or ''}{separator}{below}"


def sparse_file_is_released(current: str | None, state: HeldBack) -> bool:
    if current == state.sparse_before:
        return True
    return current is not None and current == state.sparse_released


def earlier_lines_are_missing(current: str | None, before: str | None) -> bool:
    earlier = {line for line in (before or "").split("\n") if line.strip()}
    return not earlier <= set((current or "").split("\n"))


def tree_config_for(args: Sequence[str], cwd: Path | None) -> tuple[str, ...]:
    subcommand = git_subcommand(args)
    if cwd is None or subcommand not in _TREE_MOVING:
        return ()
    if subcommand in _CAN_NAME_PATHS and any(
        arg == "--" or arg.startswith("--pathspec-from-file") for arg in args
    ):
        return ()
    state_file = state_file_of(cwd)
    return _KEEP_HELD_FILES if state_file is not None and state_file.exists() else ()
