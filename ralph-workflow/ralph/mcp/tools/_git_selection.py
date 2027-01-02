from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from ralph.mcp.tools._allowed_paths import allowed_roots, path_inside
from ralph.mcp.tools._exec_stringified_argv import strings_written_as_list
from ralph.mcp.tools.invalid_params_error import InvalidParamsError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path


class GitSelection(NamedTuple):
    ref: str | None
    paths: tuple[str, ...]
    named: str

    def operands(self, args: Sequence[str] = ()) -> list[str]:
        ref = [self.ref] if self.ref else []
        separator = ["--"] if (ref or self.paths) and "--" not in args else []
        return [*ref, *args, *separator, *self.paths]

    def or_nothing_found(self, output: str) -> str:
        if output.strip() or not self.paths:
            return output
        if self.ref:
            return f"git found nothing for {self.named} in {self.ref}.\n"
        return f"git found nothing for {self.named}.\n"


def git_selection(
    workspace: object, root: Path, cwd: Path, params: Mapping[str, object]
) -> GitSelection:
    given = _given_paths(params.get("path"))
    roots = allowed_roots(workspace, root)
    paths = [path_inside(roots, cwd, path, named=f"path '{path}'") for path in given]
    own = _repository_of(cwd.resolve())
    for name, path in zip(given, paths, strict=True):
        folder = path.parent.resolve()
        holder = own if path == own else _repository_of(folder)
        if own is not None and holder is not None and holder != own:
            inside = (folder / path.name).relative_to(holder)
            raise InvalidParamsError(
                f"path '{name}' belongs to another git repository. "
                f"Pass cwd '{holder}' and path '{inside}'"
            )
    return GitSelection(
        ref=git_ref(params.get("ref")),
        paths=tuple(f":(literal){path}" for path in paths),
        named=", ".join(given),
    )


def _repository_of(folder: Path) -> Path | None:
    return next((place for place in (folder, *folder.parents) if _is_repository(place)), None)


def _is_repository(folder: Path) -> bool:
    marker = folder / ".git"
    return marker.is_file() or (marker / "HEAD").is_file()


def git_ref(value: object) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise InvalidParamsError(f"Invalid ref: expected a string, got {type(value).__name__}")
    if value.lstrip().startswith("-"):
        raise InvalidParamsError(f"read-only git tools reject a flag-shaped ref: {value!r}")
    if "\x00" in value:
        raise InvalidParamsError(f"read-only git tools reject an embedded NUL in ref: {value!r}")
    return value


def _given_paths(value: object) -> list[str]:
    if value is None or value == "":
        return []
    listed = (strings_written_as_list(value) or value) if isinstance(value, str) else value
    entries: list[object] = list(listed) if isinstance(listed, list) else [listed]
    paths = [entry for entry in entries if isinstance(entry, str) and entry]
    if len(paths) != len(entries):
        raise InvalidParamsError("Invalid path: expected a path or a list of paths")
    return paths


__all__ = ["GitSelection", "git_ref", "git_selection"]
