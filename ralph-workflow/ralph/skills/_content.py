from __future__ import annotations

import hashlib
import json
from importlib.resources import files
from typing import TYPE_CHECKING

from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed
from ralph.skills._ownership import (
    Ownership,
    classify_entry,
    may_replace,
    newer_entry_in,
)
from ralph.skills._shipped_texts import own_text_number
from ralph.skills._upstream_install import discard_tree, put_in_place, staging_path

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.mcp.artifacts.file_backend import FileBackend


_MANAGED_MARKER = ".ralph-managed.json"


_CONTENT_DIR = files("ralph.skills") / "content"

BASELINE_SKILL_NAMES: tuple[str, ...] = tuple(
    sorted(
        path.name.removesuffix(".md")
        for path in _CONTENT_DIR.iterdir()
        if path.is_file() and path.name.endswith(".md")
    )
)


def _metadata_payload() -> dict[str, list[str]]:
    return {"skills": list(BASELINE_SKILL_NAMES)}


def list_skill_names() -> tuple[str, ...]:
    return BASELINE_SKILL_NAMES


def get_skill_content(name: str) -> str:
    if name not in BASELINE_SKILL_NAMES:
        msg = f"Unknown baseline skill: {name}"
        raise ValueError(msg)
    return (_CONTENT_DIR / f"{name}.md").read_text(encoding="utf-8")


def managed_skill_marker(name: str, *, installed_sha256: str) -> dict[str, str | int]:
    return {
        "managed_by": "ralph-workflow",
        "skill": name,
        "installed_content_sha256": installed_sha256,
        "text_number": own_text_number(name),
    }


def materialize_skills_to_dir(
    target: Path,
    *,
    backend: FileBackend = DEFAULT_FILE_BACKEND,
) -> list[str]:
    target.mkdir(parents=True, exist_ok=True)
    written_names: list[str] = []
    metadata = _metadata_payload()
    for name in BASELINE_SKILL_NAMES:
        write_text_if_changed(
            backend,
            target / f"{name}.md",
            get_skill_content(name),
            encoding="utf-8",
        )
        written_names.append(name)
    write_text_if_changed(
        backend,
        target / "metadata.json",
        json.dumps(metadata, indent=2) + "\n",
        encoding="utf-8",
    )
    return written_names


def write_skill_folder(
    skill_dir: Path, name: str, *, backend: FileBackend = DEFAULT_FILE_BACKEND
) -> bool:
    content = get_skill_content(name)
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    marker = json.dumps(managed_skill_marker(name, installed_sha256=digest), indent=2) + "\n"
    wanted = {"SKILL.md": content, _MANAGED_MARKER: marker}
    if all(_holds(backend, skill_dir / leaf, text) for leaf, text in wanted.items()):
        return False
    staged = staging_path(skill_dir)
    try:
        staged.mkdir(parents=True)
        for leaf, text in wanted.items():
            write_text_if_changed(backend, staged / leaf, text, encoding="utf-8")
        put_in_place(staged, skill_dir)
    except BaseException:
        discard_tree(staged)
        raise
    return True


def _holds(backend: FileBackend, path: Path, text: str) -> bool:
    try:
        return backend.read_text(path, encoding="utf-8") == text
    except (OSError, UnicodeDecodeError):
        return False


def _may_materialize_skill_dir(skill_dir: Path, *, replace_newer: bool) -> bool:
    if skill_dir.is_symlink():
        return False
    return classify_entry(skill_dir) is Ownership.ABSENT or may_replace(
        skill_dir, replace_newer=replace_newer
    )


def materialize_skills_to_claude_dir(
    target: Path,
    *,
    backend: FileBackend = DEFAULT_FILE_BACKEND,
    replace_newer: bool = False,
) -> list[str]:
    target.mkdir(parents=True, exist_ok=True)
    written_names: list[str] = []
    metadata = _metadata_payload()
    for name in BASELINE_SKILL_NAMES:
        skill_dir = target / name
        if not _may_materialize_skill_dir(skill_dir, replace_newer=replace_newer):
            continue
        write_skill_folder(skill_dir, name, backend=backend)
        written_names.append(name)
    metadata_file = target / "metadata.json"
    if metadata_file.is_symlink() or (metadata_file.is_file() and newer_entry_in(target)):
        return written_names
    write_text_if_changed(
        backend,
        target / "metadata.json",
        json.dumps(metadata, indent=2) + "\n",
        encoding="utf-8",
    )
    return written_names


__all__ = [
    "BASELINE_SKILL_NAMES",
    "_MANAGED_MARKER",
    "get_skill_content",
    "list_skill_names",
    "managed_skill_marker",
    "materialize_skills_to_claude_dir",
    "materialize_skills_to_dir",
    "write_skill_folder",
]
