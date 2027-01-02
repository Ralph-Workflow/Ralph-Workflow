from __future__ import annotations

import uuid
from contextlib import contextmanager
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git._held_back_state import worktree_git_dir
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed
from ralph.phases._agent_internal_paths import WRITE_STAGING_NAME
from ralph.project_policy.development_set_aside import ERRORS, ralph_stashes
from ralph.project_policy.landing_lock import STATE_FOLDER, unfinished_landings
from ralph.workspace._whole_write import append_whole_text, copy_whole_file
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from ralph.project_policy.landing_lock import Landing

__all__ = [
    "copy_across",
    "finish_landing",
    "folder_for_copies",
    "keep_copies",
    "new_copies",
    "remove_copies",
    "remove_half_copies",
    "settle_copies_without_a_record",
]

_PREFIX: Final = "landing-"
_SPARE: Final = ".spare"
_ACROSS: Final = ".across"


def folder_for_copies(root: Path) -> Path:
    return (root / ".agent").resolve() / "tmp"


def _copies_of(scratch: Path, name: str) -> list[Path]:
    return sorted(scratch.glob(f"{_PREFIX}{name}-*"))


@contextmanager
def new_copies(scratch: Path, name: str) -> Iterator[Path]:
    scratch.parent.mkdir(exist_ok=True)
    scratch.mkdir(exist_ok=True)
    folder = scratch / f"{_PREFIX}{name}-{uuid.uuid4().hex}"
    folder.mkdir(mode=0o700)
    try:
        yield folder
    finally:
        remove_copies(scratch, name)


def remove_copies(scratch: Path, name: str) -> str:
    try:
        for folder in _copies_of(scratch, name):
            FsWorkspace(scratch).delete(folder.name, recursive=True)
    except ERRORS as exc:
        return f"{scratch / _PREFIX}{name}-* could not be deleted ({exc})"
    return ""


def _say_that_copies_stay(reason: str) -> None:
    logger.warning(
        "{}. These copies of files from a stopped run are not needed any more; the next start "
        "tries again to delete them",
        reason,
    )


def finish_landing(scratch: Path, landing: Landing) -> None:
    reason = remove_copies(scratch, landing.name) if landing.content_is_back else ""
    if reason:
        _say_that_copies_stay(reason)
        try:
            spare = landing.folder / f"{landing.name}{_SPARE}"
            write_text_if_changed(DEFAULT_FILE_BACKEND, spare, "")
        except OSError as exc:
            logger.warning("it could not be noted that these copies are not needed: {}", exc)
    landing.finish()


def keep_copies(scratch: Path, name: str) -> list[str]:
    kept: list[str] = []
    for folder in _copies_of(scratch, name):
        place = folder.with_name(f"kept-{folder.name}")
        try:
            folder.rename(place)
        except OSError as exc:
            logger.warning("{} could not be renamed: {}", folder, exc)
            place = folder
        kept.append(
            f"{place} holds files of a stopped run. Its stash is gone, and it is not certain that "
            f"these files are back, so they stay there; remove the folder if you do not need it"
        )
    return kept


def _remove_spare_copies(root: Path, scratch: Path) -> frozenset[str]:
    git_dir = worktree_git_dir(root)
    if git_dir is None:
        return frozenset()
    still_there: set[str] = set()
    for spare in (git_dir / STATE_FOLDER).glob(f"*{_SPARE}"):
        name = spare.name.removesuffix(_SPARE)
        reason = remove_copies(scratch, name)
        if reason:
            still_there.add(name)
            _say_that_copies_stay(reason)
        else:
            _delete_note(spare)
    return frozenset(still_there)


def settle_copies_without_a_record(root: Path, scratch: Path) -> list[str]:
    known = {landing.name for landing in unfinished_landings(root)}
    known |= _remove_spare_copies(root, scratch)
    found = {folder.name.split("-")[1] for folder in _copies_of(scratch, "*")} - known
    kept: list[str] = []
    for name in sorted(found):
        try:
            in_a_stash = any(f" {name})" in subject for subject in ralph_stashes(root).values())
        except ERRORS as exc:
            logger.warning("files of a stopped run stay in {}: {}", scratch, exc)
            continue
        if not in_a_stash:
            kept.extend(keep_copies(scratch, name))
            continue
        reason = remove_copies(scratch, name)
        if reason:
            _say_that_copies_stay(reason)
    return kept


def _name_across(name: str) -> str:
    return f"{WRITE_STAGING_NAME}.{_PREFIX}{name}"


def copy_across(root: Path, landing: Landing, source: Path, path: str) -> None:
    append_whole_text(landing.folder / f"{landing.name}{_ACROSS}", f"{path}\0")
    copy_whole_file(
        DEFAULT_FILE_BACKEND, source, root / path, staging_name=_name_across(landing.name)
    )


def _delete_note(note: Path) -> None:
    try:
        note.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("{} is not needed any more, but could not be deleted: {}", note, exc)


def _remove_half_copies_of(root: Path, note: Path) -> str:
    try:
        paths = {path for path in note.read_text(encoding="utf-8").split("\0") if path}
    except (OSError, UnicodeError) as exc:
        return f"{note} could not be read: {exc}"
    for path in sorted(paths):
        half = (root / path).with_name(_name_across(note.name.removesuffix(_ACROSS)))
        try:
            half.unlink(missing_ok=True)
        except NotADirectoryError:
            continue
        except OSError as exc:
            return f"{half} is half a copy of a file and could not be deleted: {exc}"
    return ""


def remove_half_copies(root: Path) -> list[str]:
    git_dir = worktree_git_dir(root)
    if git_dir is None:
        return []
    reasons: list[str] = []
    for note in sorted((git_dir / STATE_FOLDER).glob(f"*{_ACROSS}")):
        reason = _remove_half_copies_of(root, note)
        if reason:
            reasons.append(reason)
        else:
            _delete_note(note)
    return reasons
