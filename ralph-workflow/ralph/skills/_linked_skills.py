from __future__ import annotations

from typing import TYPE_CHECKING, Final

from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import atomic_write_text_if_changed
from ralph.skills._agent_paths import project_sibling_skill_roots, project_skill_root
from ralph.skills._content import BASELINE_SKILL_NAMES
from ralph.skills._installer import _conflicting_sibling_dirs, _is_the_same
from ralph.skills._ownership import MANAGED_MARKER_NAME, leads_to

if TYPE_CHECKING:
    from pathlib import Path

_TOLD: Final = ".agent/tmp/linked_skills_told.txt"


def _links_of(skill_dir: Path, canonical_dir: Path) -> list[Path]:
    if skill_dir.is_symlink():
        mirrors = skill_dir != canonical_dir and (
            leads_to(skill_dir, canonical_dir) or _is_the_same(skill_dir, canonical_dir)
        )
        return [] if mirrors else [skill_dir]
    return [
        path
        for path in (skill_dir / "SKILL.md", skill_dir / MANAGED_MARKER_NAME)
        if path.is_symlink()
    ]


def _linked_paths(workspace_root: Path) -> list[Path]:
    canonical = project_skill_root(workspace_root)
    metadata = canonical / "metadata.json"
    found = [metadata] if metadata.is_symlink() else []
    seen: set[Path] = set()
    siblings = (
        sibling.resolve(workspace_root) for sibling in project_sibling_skill_roots(workspace_root)
    )
    for root in (canonical, *siblings):
        if root.is_symlink() and not root.exists():
            found.append(root)
            continue
        if root.resolve() in seen:
            continue
        seen.add(root.resolve())
        for name in BASELINE_SKILL_NAMES:
            found.extend(_links_of(root / name, canonical / name))
    return found


def linked_skills_notice(workspace_root: Path) -> str:
    linked = _linked_paths(workspace_root)
    if not linked:
        return ""
    names = ", ".join(path.relative_to(workspace_root).as_posix() for path in linked)
    return (
        f"Ralph Workflow does not update skills behind a symbolic link: {names}. "
        "To get its own version, delete the link and start again. This is said once."
    )


def first_linked_skills_notice(workspace_root: Path) -> str:
    notice = linked_skills_notice(workspace_root)
    told = workspace_root / _TOLD
    if not notice:
        return ""
    told.parent.mkdir(parents=True, exist_ok=True)
    is_new = atomic_write_text_if_changed(
        DEFAULT_FILE_BACKEND, told, notice, tmp_path=told.with_suffix(".tmp")
    )
    return notice if is_new else ""


def failures_without_a_link(workspace_root: Path, failures: list[str]) -> list[str]:
    linked = {
        path.parent if path.name in ("SKILL.md", MANAGED_MARKER_NAME) else path
        for path in _linked_paths(workspace_root)
    }
    canonical = project_skill_root(workspace_root)
    unexplained = {
        path.name for path in _conflicting_sibling_dirs(workspace_root) if path not in linked
    }
    explained = {
        f"skills-unknown-ownership-{path.name}" for path in linked if path.parent == canonical
    } | {
        f"sibling-conflict-{path.name}"
        for path in linked
        if path.parent != canonical and path.name not in unexplained
    }
    return [failure for failure in failures if failure not in explained]


__all__ = ["failures_without_a_link", "first_linked_skills_notice", "linked_skills_notice"]
