from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from ralph.mcp.tools._allowed_paths import allowed_roots, require_inside
from ralph.mcp.tools.invalid_params_error import InvalidParamsError

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path


class ExecDirectory(NamedTuple):
    path: Path
    root: Path

    @property
    def label(self) -> str | None:
        return directory_label(self.root, self.path)

    @property
    def suffix(self) -> str:
        return f" in {self.label}" if self.label else ""


def directory_label(root: Path, path: Path) -> str | None:
    if path == root:
        return None
    resolved_root = root.resolve()
    return str(path.relative_to(resolved_root) if path.is_relative_to(resolved_root) else path)


def exec_directory(workspace: object, root: Path, params: Mapping[str, object]) -> ExecDirectory:
    requested = params.get("cwd")
    if requested is None or requested == "":
        return ExecDirectory(root, root)
    if not isinstance(requested, str):
        raise InvalidParamsError(f"'cwd' must be a string, got {type(requested).__name__}")
    if "\x00" in requested:
        raise InvalidParamsError("'cwd' must not contain an embedded NUL")
    path = (root / requested).resolve()
    require_inside(allowed_roots(workspace, root), path, named=f"cwd '{requested}'")
    if not path.exists():
        raise InvalidParamsError(f"cwd '{requested}' does not exist (looked for {path})")
    if not path.is_dir():
        raise InvalidParamsError(f"cwd '{requested}' is not a directory")
    return ExecDirectory(root if path == root.resolve() else path, root)


__all__ = ["ExecDirectory", "directory_label", "exec_directory"]
