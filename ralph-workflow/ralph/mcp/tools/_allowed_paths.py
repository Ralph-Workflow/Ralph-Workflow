from __future__ import annotations

import os
from pathlib import Path
from typing import Protocol, runtime_checkable

from ralph.mcp.tools.invalid_params_error import InvalidParamsError


@runtime_checkable
class _HasAllowedRoots(Protocol):
    def allowed_roots(self) -> list[str]: ...


def allowed_roots(workspace: object, root: Path) -> list[Path]:
    folders = workspace.allowed_roots() if isinstance(workspace, _HasAllowedRoots) else [root]
    return [Path(folder).resolve() for folder in folders]


def require_inside(roots: list[Path], path: Path, *, named: str) -> None:
    if not any(path.is_relative_to(folder) for folder in roots):
        raise InvalidParamsError(
            f"{named} is outside the allowed roots: {', '.join(map(str, roots))}"
        )


def path_inside(roots: list[Path], base: Path, requested: str, *, named: str) -> Path:
    if "\x00" in requested:
        raise InvalidParamsError(f"{named} must not contain an embedded NUL")
    path = Path(os.path.normpath(base.resolve() / requested))
    require_inside(roots, path, named=named)
    require_inside(roots, path.resolve(), named=named)
    return path


__all__ = ["allowed_roots", "path_inside", "require_inside"]
