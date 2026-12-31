from __future__ import annotations

import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Final

from ralph.git.git_call_policy import GIT_CALL_FAILURES
from ralph.git.subprocess_runner import GitRunOptions, run_git

if TYPE_CHECKING:
    from collections.abc import Callable

_NAMES_PER_PICTURE: Final = 9
_GIT_TIMEOUT_SECONDS: Final = 10.0


class CaptureOutputFolder:
    def __init__(self, workspace_root: Path, relpath: str) -> None:
        self.path = (workspace_root / relpath).resolve()
        if not self.path.is_relative_to(workspace_root):
            raise ValueError(f"output_dir_relpath={relpath!r} resolves outside the workspace root")
        self.path.mkdir(parents=True, exist_ok=True)
        self._reached_by_a_link = self.path != workspace_root / relpath
        self._tracked: tuple[Path, ...] | None = ()
        if any(self.path.iterdir()):
            self._tracked = _tracked_files(self.path)

    def free_path(self, picture: str) -> Path:
        for number in range(1, _NAMES_PER_PICTURE + 1):
            path = self.path / (f"{picture}.png" if number == 1 else f"{picture}-{number}.png")
            if not path.exists() and not path.is_symlink():
                return path
            if self._removed(path):
                return path
        raise FileExistsError(
            f"{self.path} holds {_NAMES_PER_PICTURE} outputs of the picture {picture} that Ralph "
            "must not or cannot remove; move them elsewhere"
        )

    def _removed(self, path: Path) -> bool:
        remove = self._removal(path)
        if remove is None:
            return False
        try:
            remove(path)
        except OSError:
            return False
        return True

    def _removal(self, path: Path) -> Callable[[Path], None] | None:
        if self._tracked is None or any(
            file == path or path in file.parents for file in self._tracked
        ):
            return None
        if path.is_symlink() or path.is_file():
            return Path.unlink
        if self._reached_by_a_link or not path.is_dir() or _holds_something_to_keep(path):
            return None
        return shutil.rmtree


def _holds_something_to_keep(folder: Path) -> bool:
    for place, folders, files in folder.walk():
        bare_repository = "HEAD" in files and {"objects", "refs"} <= set(folders)
        if bare_repository or ".git" in (*folders, *files) or place.is_mount():
            return True
    return False


def _tracked_files(folder: Path) -> tuple[Path, ...] | None:
    if not any((parent / ".git").exists() for parent in (folder, *folder.parents)):
        return ()
    try:
        listed = run_git(
            ("ls-files", "-z", "--", "."),
            cwd=folder,
            label="capture-output-tracked",
            options=GitRunOptions(timeout=_GIT_TIMEOUT_SECONDS),
        )
    except GIT_CALL_FAILURES:
        return None
    if listed.returncode != 0:
        return None
    return tuple(folder / name for name in listed.stdout.split("\0") if name)


__all__ = ["CaptureOutputFolder"]
