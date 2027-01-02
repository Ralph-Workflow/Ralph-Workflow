from __future__ import annotations

import hashlib
import json
from enum import StrEnum
from typing import TYPE_CHECKING, cast

from ralph.skills._shipped_texts import own_text_number, recorded_text_number

if TYPE_CHECKING:
    from pathlib import Path

MANAGED_MARKER_NAME: str = ".ralph-managed.json"

RALPH_MANAGED_BY: frozenset[str] = frozenset({"ralph-workflow", "ralph-baseline"})

UNIVERSAL_MANAGED_BY: str = "ralph-universal"

LEGACY_MANAGED_FILE: str = "SKILL.md"


class Ownership(StrEnum):
    ABSENT = "absent"
    MANAGED = "managed"
    NEWER = "newer"
    USER_EDITED = "user-edited"
    USER_OWNED = "user-owned"
    FOREIGN = "foreign"
    UNKNOWN = "unknown"


def read_managed_marker(skill_dir: Path) -> dict[str, object] | None:
    try:
        raw: object = json.loads(
            (skill_dir / MANAGED_MARKER_NAME).read_text(encoding="utf-8"),
        )
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    return cast("dict[str, object]", raw)


def recorded_managed_files(marker: dict[str, object]) -> dict[str, str] | None:
    files = marker.get("files")
    if files is not None:
        if not isinstance(files, dict):
            return None
        recorded: dict[str, str] = {}
        for relpath, digest in files.items():
            if not isinstance(relpath, str) or not isinstance(digest, str):
                return None
            recorded[relpath] = digest
        return recorded
    digest = marker.get("installed_content_sha256")
    if isinstance(digest, str) and digest:
        return {LEGACY_MANAGED_FILE: digest}
    return None


def verified_recorded_files(marker: dict[str, object]) -> dict[str, str] | None:
    recorded = recorded_managed_files(marker)
    if recorded is None:
        return None
    aggregate = marker.get("installed_sha256")
    if isinstance(aggregate, str) and aggregate and aggregate != manifest_digest(recorded):
        return None
    return recorded


def manifest_digest(recorded: dict[str, str]) -> str:
    manifest = dict(sorted(recorded.items()))
    payload = json.dumps(manifest, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _stays_inside(link: Path, skill_dir: Path) -> bool:
    return link.resolve().is_relative_to(skill_dir.resolve())


def managed_content_matches(skill_dir: Path, recorded: dict[str, str]) -> bool:
    on_disk: set[str] = set()
    try:
        for path in skill_dir.rglob("*"):
            relpath = path.relative_to(skill_dir).as_posix()
            if path.is_symlink() and not (relpath in recorded and _stays_inside(path, skill_dir)):
                return False
            if relpath == MANAGED_MARKER_NAME or not path.is_file():
                continue
            on_disk.add(relpath)
    except (OSError, RuntimeError):
        return False
    if on_disk != set(recorded):
        return False
    for relpath, digest in recorded.items():
        try:
            actual = hashlib.sha256((skill_dir / relpath).read_bytes()).hexdigest()
        except OSError:
            return False
        if actual != digest:
            return False
    return True


def is_linked_skill(skill_dir: Path) -> bool:
    return any(
        path.is_symlink()
        for path in (skill_dir, skill_dir / LEGACY_MANAGED_FILE, skill_dir / MANAGED_MARKER_NAME)
    )


def leads_to(link: Path, target: Path) -> bool:
    named = link.parent.resolve() / link.readlink()
    return named.parent.resolve() / named.name == target.parent.resolve() / target.name


def classify_entry(entry: Path) -> Ownership:
    if entry.is_symlink():
        return _classify_symlink(entry)
    return _classify_path(entry)


def may_replace(entry: Path, *, replace_newer: bool = False) -> bool:
    ownership = classify_entry(entry)
    return ownership is Ownership.MANAGED or (replace_newer and ownership is Ownership.NEWER)


def newer_entry_in(root: Path) -> bool:
    try:
        return any(classify_entry(entry) is Ownership.NEWER for entry in root.iterdir())
    except OSError:
        return False


def may_delete(entry: Path) -> bool:
    return classify_entry(entry) is Ownership.MANAGED


def _classify_symlink(entry: Path) -> Ownership:
    try:
        resolved = entry.resolve(strict=True)
    except (OSError, RuntimeError):
        return Ownership.UNKNOWN
    ownership = _classify_path(resolved)
    return ownership if ownership in (Ownership.MANAGED, Ownership.NEWER) else Ownership.USER_OWNED


def _classify_path(path: Path) -> Ownership:
    if not path.exists():
        return Ownership.ABSENT
    if not path.is_dir():
        return Ownership.USER_OWNED
    if not (path / MANAGED_MARKER_NAME).exists():
        return Ownership.USER_OWNED
    marker = read_managed_marker(path)
    if marker is None:
        return Ownership.UNKNOWN
    return _classify_marked_path(path, marker)


def _classify_marked_path(path: Path, marker: dict[str, object]) -> Ownership:
    managed_by = marker.get("managed_by")
    if managed_by == UNIVERSAL_MANAGED_BY:
        return Ownership.FOREIGN
    recorded = verified_recorded_files(marker)
    if recorded is None:
        return Ownership.UNKNOWN
    if not _is_ralph_owner(managed_by):
        return Ownership.FOREIGN
    if not managed_content_matches(path, recorded):
        return Ownership.USER_EDITED
    if recorded_text_number(marker) > own_text_number(str(marker.get("skill"))):
        return Ownership.NEWER
    return Ownership.MANAGED


def _is_ralph_owner(managed_by: object) -> bool:
    if managed_by is None:
        return True
    return isinstance(managed_by, str) and managed_by in RALPH_MANAGED_BY


__all__ = [
    "LEGACY_MANAGED_FILE",
    "MANAGED_MARKER_NAME",
    "RALPH_MANAGED_BY",
    "UNIVERSAL_MANAGED_BY",
    "Ownership",
    "classify_entry",
    "is_linked_skill",
    "leads_to",
    "managed_content_matches",
    "manifest_digest",
    "may_delete",
    "may_replace",
    "newer_entry_in",
    "read_managed_marker",
    "recorded_managed_files",
    "verified_recorded_files",
]
