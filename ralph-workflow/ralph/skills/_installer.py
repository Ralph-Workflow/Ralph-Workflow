from __future__ import annotations

import hashlib
import json
import os
import shutil
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast

from git import GitCommandError, InvalidGitRepositoryError, NoSuchPathError, Repo

from ralph._typed_attrs import read_attr
from ralph.checked_accessors import optional_str
from ralph.git.scoped_auto_commit import capture_pre_write_contents, snapshot_dirty_paths_strict
from ralph.program_name import started_command
from ralph.skills._agent_paths import (
    AgentSkillRoot,
    agent_skill_roots,
    canonical_agent_skill_root,
    project_sibling_skill_roots,
    project_skill_root,
    sibling_agent_skill_roots,
)
from ralph.skills._capability_entry import CapabilityEntry
from ralph.skills._capability_status import CapabilityStatus
from ralph.skills._content import (
    _MANAGED_MARKER,
    BASELINE_SKILL_NAMES,
    get_skill_content,
    materialize_skills_to_claude_dir,
    write_skill_folder,
)
from ralph.skills._folder_lock import (
    EXPLICIT_INSTALL_WAIT_SECONDS,
    FolderLock,
    publication_lock_path,
    skill_folders_lock,
)
from ralph.skills._installer_candidates import _candidate_skill_paths, _diff_written_paths
from ralph.skills._ownership import (
    Ownership,
    classify_entry,
    is_linked_skill,
    may_replace,
    newer_entry_in,
)
from ralph.skills._prune import (
    _prune_failure_codes,
    _prune_removed_baseline_skills,
    _prune_user_global_skill_roots,
)
from ralph.skills._shipped_texts import own_text_number, recorded_text_number
from ralph.skills._upstream_install import (
    discard_tree,
    place_link,
    put_in_place,
    staging_path,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from ralph.skills._project_paths import ProjectAgentSkillRoot


@dataclass(frozen=True)
class ProjectSkillInstallOutcome:
    entry: CapabilityEntry
    failures: list[str]
    written_paths: list[str] = field(default_factory=list)
    pre_contents: dict[str, str | None] = field(default_factory=dict)
    intentional_transitions: frozenset[str] = field(default_factory=frozenset)


def install_project_baseline_skills_with_diff(
    workspace_root: Path, *, replace_newer: bool = False
) -> ProjectSkillInstallOutcome:
    candidates = _candidate_skill_paths(workspace_root)
    pre_contents = capture_pre_write_contents(workspace_root, candidates)
    dirty_paths = _dirty_tracked_paths(workspace_root, candidates)
    user_dirty_descendants = dirty_paths if dirty_paths is not None else frozenset(candidates)
    with _project_skills_lock(workspace_root, wait_seconds=EXPLICIT_INSTALL_WAIT_SECONDS) as lock:
        if lock is FolderLock.BUSY:
            entry, failures = _skills_are_busy()
        else:
            entry, failures = _install_project_skills(
                workspace_root,
                finish_swaps=lock is FolderLock.HELD,
                replace_newer=replace_newer,
            )
    written = _skill_sync_written_paths(workspace_root, candidates, pre_contents)
    transition_roots = {
        path
        for path in candidates
        if any(other != path and other.startswith(f"{path}/") for other in candidates)
    }
    intentional = frozenset(
        root
        for root in transition_roots
        if not any(
            descendant in user_dirty_descendants
            for descendant in candidates
            if descendant != root and descendant.startswith(f"{root}/")
        )
    )
    return ProjectSkillInstallOutcome(
        entry=entry,
        failures=failures,
        written_paths=written,
        pre_contents={path: pre_contents[path] for path in written},
        intentional_transitions=intentional,
    )


def _dirty_tracked_paths(
    workspace_root: Path,
    candidates: list[str],
) -> frozenset[str] | None:
    dirty = snapshot_dirty_paths_strict(workspace_root)
    if dirty is None:
        return None
    return frozenset(path for path in candidates if path in dirty)


def _skill_sync_written_paths(
    workspace_root: Path,
    candidates: list[str],
    pre_contents: dict[str, str | None],
) -> list[str]:
    written = _diff_written_paths(workspace_root, candidates, pre_contents)
    for conflict_dir in _conflicting_sibling_dirs(workspace_root):
        try:
            relative = str(conflict_dir.relative_to(workspace_root))
        except ValueError:
            continue
        prefix = f"{relative}/"
        skipped_descendants = _worktree_modified_paths(workspace_root, relative)
        reportable = [
            path
            for path in candidates
            if path.startswith(prefix) and path in skipped_descendants and path in pre_contents
        ]
        if not reportable:
            continue
        for path in reportable:
            if path not in written:
                written.append(path)
        if relative in pre_contents and relative not in written:
            written.append(relative)
    return written


def _worktree_modified_paths(workspace_root: Path, relative: str) -> frozenset[str]:
    try:
        repo = Repo(str(workspace_root), search_parent_directories=False)
    except (InvalidGitRepositoryError, NoSuchPathError, OSError, ValueError):
        return frozenset()
    try:
        raw_output: object = repo.git.diff("--name-only", "--", relative)
        raw = optional_str(raw_output) or ""
    except (GitCommandError, OSError):
        return frozenset()
    finally:
        close = read_attr(repo, "close", None)
        if callable(close):
            close()
    return frozenset(line.strip() for line in raw.splitlines() if line.strip())


def _now_iso() -> str:
    return datetime.now(tz=UTC).isoformat()


def _dedupe_failure_codes(codes: list[str]) -> list[str]:
    unique: list[str] = []
    for code in codes:
        if code not in unique:
            unique.append(code)
    return unique


def _installed_skills_dir() -> Path:
    return canonical_agent_skill_root().resolve()


def _find_conflicts(target_dir: Path) -> list[str]:
    conflicts: list[str] = []
    for name in BASELINE_SKILL_NAMES:
        skill_file = target_dir / name / "SKILL.md"
        if not skill_file.exists() or is_linked_skill(target_dir / name):
            continue
        marker_file = target_dir / name / _MANAGED_MARKER
        if marker_file.exists():
            continue
        if skill_file.read_text(encoding="utf-8") != get_skill_content(name):
            conflicts.append(name)
    return conflicts


def _unknown_ownership_failure_codes(target_dir: Path) -> list[str]:
    return [
        f"skills-unknown-ownership-{name}"
        for name in BASELINE_SKILL_NAMES
        if classify_entry(target_dir / name) is Ownership.UNKNOWN
    ]


def _compute_skill_hash(name: str) -> str:
    return hashlib.sha256(get_skill_content(name).encode("utf-8")).hexdigest()


def _next_link(link: Path) -> Path:
    named = link.parent.resolve() / link.readlink()
    return named.parent.resolve() / named.name


def _leads_back_to_itself(entry: Path) -> bool:
    start = link = entry.parent.resolve() / entry.name
    seen: set[Path] = set()
    try:
        while link.is_symlink() and link not in seen:
            seen.add(link)
            link = _next_link(link)
    except (OSError, RuntimeError):
        return False
    return bool(seen) and link == start


def _remove_links_in_a_circle(root: Path) -> None:
    entries = [root / name for name in BASELINE_SKILL_NAMES]
    for entry in [entry for entry in entries if _leads_back_to_itself(entry)]:
        entry.unlink()


@contextmanager
def _project_skills_lock(
    workspace_root: Path, *, wait_seconds: float = 0.0
) -> Iterator[FolderLock]:
    root = project_skill_root(workspace_root)
    if _project_root_outside_workspace(workspace_root) is None:
        with suppress(OSError):
            root.mkdir(parents=True, exist_ok=True)
    if not root.is_dir():
        yield FolderLock.UNAVAILABLE
        return
    with skill_folders_lock(root, wait_seconds=wait_seconds) as lock:
        yield lock


def _is_the_same(first: Path, second: Path) -> bool:
    try:
        return first.resolve(strict=True) == second.resolve(strict=True)
    except (OSError, RuntimeError):
        return False


def _takes_no_mirror(sibling_root: Path, canonical_root: Path) -> bool:
    dangling = sibling_root.is_symlink() and not sibling_root.exists()
    return dangling or _is_the_same(sibling_root, canonical_root)


def _needs_no_link(sibling_dir: Path, canonical_target: Path) -> bool:
    dangling = canonical_target.is_symlink() and not canonical_target.exists()
    return dangling or _is_the_same(sibling_dir, canonical_target)


def _is_kept_newer_sibling(sibling_dir: Path, canonical_target: Path) -> bool:
    return classify_entry(sibling_dir) is Ownership.NEWER and sibling_dir.resolve(
        strict=False
    ) != canonical_target.resolve(strict=False)


def _may_mirror_sibling_entry(
    sibling_dir: Path, canonical_target: Path, *, replace_newer: bool
) -> bool:
    if not sibling_dir.exists() and not sibling_dir.is_symlink():
        return True
    if sibling_dir.is_symlink():
        return _may_replace_sibling_symlink(
            sibling_dir, canonical_target, replace_newer=replace_newer
        )
    return may_replace(sibling_dir, replace_newer=replace_newer)


def _mirror_skill_to_sibling_root(
    *,
    skill_name: str,
    sibling_root: AgentSkillRoot,
    canonical_root: Path,
    replace_newer: bool = False,
) -> str | None:
    sibling_dir = sibling_root.resolve() / skill_name
    canonical_target = canonical_root / skill_name
    if _needs_no_link(sibling_dir, canonical_target):
        return None
    if not replace_newer and _is_kept_newer_sibling(sibling_dir, canonical_target):
        return None
    if not _may_mirror_sibling_entry(sibling_dir, canonical_target, replace_newer=replace_newer):
        return f"sibling-conflict-{skill_name}"
    try:
        place_link(sibling_dir, canonical_root / skill_name)
    except OSError:
        return f"sibling-materialize-failed-{skill_name}"
    return None


def _mirror_metadata(sibling_metadata: Path, canonical_metadata: Path) -> bool:
    if sibling_metadata.is_symlink() and sibling_metadata.exists():
        return True
    if canonical_metadata.is_symlink() or sibling_metadata.is_dir():
        return canonical_metadata.is_symlink()
    staged = staging_path(sibling_metadata)
    try:
        try:
            staged.symlink_to(canonical_metadata)
        except OSError:
            shutil.copy2(canonical_metadata, staged)
        put_in_place(staged, sibling_metadata)
    except OSError:
        discard_tree(staged)
        return False
    return True


def _mirror_baseline_skills_to_siblings(
    canonical_root: Path, *, replace_newer: bool = False
) -> list[str]:
    failures: list[str] = []
    for sibling in sibling_agent_skill_roots():
        sibling_resolved = sibling.resolve()
        if _takes_no_mirror(sibling_resolved, canonical_root):
            continue
        sibling_resolved.mkdir(parents=True, exist_ok=True)
        if not _mirror_metadata(
            sibling_resolved / "metadata.json", canonical_root / "metadata.json"
        ):
            failures.append("sibling-materialize-failed-metadata")
        for name in BASELINE_SKILL_NAMES:
            failure = _mirror_skill_to_sibling_root(
                skill_name=name,
                sibling_root=sibling,
                canonical_root=canonical_root,
                replace_newer=replace_newer,
            )
            if failure is not None:
                failures.append(failure)
    return failures


def _skills_are_busy() -> tuple[CapabilityEntry, list[str]]:
    return (
        CapabilityEntry(status=CapabilityStatus.NEEDS_REPAIR, last_check_fail_iso=_now_iso()),
        ["skills-busy-in-another-run"],
    )


def install_baseline_skills(
    target_dir: Path | None = None, *, replace_newer: bool = False
) -> tuple[CapabilityEntry, list[str]]:
    if target_dir is not None:
        return _install_skills(target_dir, target_dir=target_dir, replace_newer=replace_newer)
    with skill_folders_lock(
        publication_lock_path(), wait_seconds=EXPLICIT_INSTALL_WAIT_SECONDS
    ) as lock:
        if lock is FolderLock.BUSY:
            return _skills_are_busy()
        return _install_skills(
            _installed_skills_dir(),
            finish_swaps=lock is FolderLock.HELD,
            replace_newer=replace_newer,
        )


def _install_skills(
    resolved_target_dir: Path,
    *,
    target_dir: Path | None = None,
    finish_swaps: bool = False,
    replace_newer: bool,
) -> tuple[CapabilityEntry, list[str]]:
    canonical_failures = _find_conflicts(resolved_target_dir)
    if canonical_failures:
        return (
            CapabilityEntry(
                status=CapabilityStatus.NEEDS_REPAIR,
                last_check_fail_iso=_now_iso(),
            ),
            [f"skills-conflict-{name}" for name in canonical_failures],
        )
    try:
        _remove_links_in_a_circle(resolved_target_dir)
        unknown_failures = _unknown_ownership_failure_codes(resolved_target_dir)
        materialize_skills_to_claude_dir(resolved_target_dir, replace_newer=replace_newer)
    except OSError:
        return (
            CapabilityEntry(
                status=CapabilityStatus.NEEDS_REPAIR,
                last_check_fail_iso=_now_iso(),
            ),
            ["skills-materialize-failed"],
        )
    if target_dir is not None:
        prune_failures = _prune_failure_codes(
            _prune_removed_baseline_skills(resolved_target_dir, replace_newer=replace_newer)
        )
        failures = _dedupe_failure_codes([*unknown_failures, *prune_failures])
        if failures:
            return (
                CapabilityEntry(
                    status=CapabilityStatus.NEEDS_REPAIR,
                    last_check_fail_iso=_now_iso(),
                ),
                failures,
            )
        return (
            CapabilityEntry(
                status=CapabilityStatus.INSTALLED_HEALTHY,
                last_check_ok_iso=_now_iso(),
            ),
            [],
        )
    sibling_failures = _mirror_baseline_skills_to_siblings(
        resolved_target_dir, replace_newer=replace_newer
    )
    prune_failures = _prune_user_global_skill_roots(
        finish_swaps=finish_swaps, replace_newer=replace_newer
    )
    failures = _dedupe_failure_codes([*unknown_failures, *sibling_failures, *prune_failures])
    if failures:
        return (
            CapabilityEntry(
                status=CapabilityStatus.NEEDS_REPAIR,
                last_check_fail_iso=_now_iso(),
            ),
            failures,
        )
    return (
        CapabilityEntry(
            status=CapabilityStatus.INSTALLED_HEALTHY,
            last_check_ok_iso=_now_iso(),
        ),
        [],
    )


def _may_replace_sibling_symlink(
    sibling_dir: Path, canonical_target: Path, *, replace_newer: bool
) -> bool:
    try:
        resolved = sibling_dir.resolve(strict=True)
    except (OSError, RuntimeError):
        return False
    if resolved == canonical_target.resolve(strict=False):
        return True
    return may_replace(sibling_dir, replace_newer=replace_newer)


def _sibling_entry_conflict(sibling_dir: Path, canonical_target: Path) -> bool:
    return not _may_mirror_sibling_entry(sibling_dir, canonical_target, replace_newer=True)


def _conflicting_sibling_dirs(workspace_root: Path) -> list[Path]:
    canonical = project_skill_root(workspace_root)
    conflicts: list[Path] = []
    for sibling in project_sibling_skill_roots(workspace_root):
        sibling_root = sibling.resolve(workspace_root)
        if _takes_no_mirror(sibling_root, canonical):
            continue
        for name in BASELINE_SKILL_NAMES:
            sibling_dir = sibling_root / name
            if _sibling_entry_conflict(sibling_dir, canonical / name):
                conflicts.append(sibling_dir)
    return conflicts


def _materialize_project_sibling_dir(
    sibling_dir: Path, canonical_root: Path, skill_name: str, *, replace_newer: bool
) -> str | None:
    canonical_target = canonical_root / skill_name
    if _needs_no_link(sibling_dir, canonical_target):
        return None
    if not replace_newer and _is_kept_newer_sibling(sibling_dir, canonical_target):
        return None
    if _sibling_entry_conflict(sibling_dir, canonical_target):
        return f"sibling-conflict-{skill_name}"
    try:
        target = canonical_root.resolve() / skill_name
        link_text = Path(os.path.relpath(target, start=sibling_dir.parent.resolve()))
        place_link(sibling_dir, canonical_target, link_text=link_text)
    except OSError:
        return f"sibling-materialize-failed-{skill_name}"
    return None


def _materialize_canonical_skill(canonical: Path, skill_name: str) -> bool:
    try:
        skill_dir = canonical / skill_name
        if skill_dir.is_symlink() or (skill_dir.exists() and not may_replace(skill_dir)):
            return False
        return write_skill_folder(skill_dir, skill_name)
    except OSError:
        return False


def install_project_baseline_skills(
    workspace_root: Path, *, replace_newer: bool = False
) -> tuple[CapabilityEntry, list[str]]:
    with _project_skills_lock(workspace_root) as lock:
        if lock is FolderLock.BUSY:
            return CapabilityEntry(status=CapabilityStatus.INSTALLED_HEALTHY), []
        return _install_project_skills(
            workspace_root, finish_swaps=lock is FolderLock.HELD, replace_newer=replace_newer
        )


def _install_project_skills(
    workspace_root: Path, *, finish_swaps: bool, replace_newer: bool
) -> tuple[CapabilityEntry, list[str]]:
    containment_failure = _project_root_outside_workspace(workspace_root)
    if containment_failure is not None:
        return (
            CapabilityEntry(
                status=CapabilityStatus.NEEDS_REPAIR,
                last_check_fail_iso=_now_iso(),
            ),
            [containment_failure],
        )
    canonical = project_skill_root(workspace_root)
    canonical_failures = _find_conflicts(canonical)
    if canonical_failures:
        return (
            CapabilityEntry(
                status=CapabilityStatus.NEEDS_REPAIR,
                last_check_fail_iso=_now_iso(),
            ),
            [f"skills-conflict-{name}" for name in canonical_failures],
        )
    try:
        _remove_links_in_a_circle(canonical)
        unknown_failures = _unknown_ownership_failure_codes(canonical)
        materialize_skills_to_claude_dir(canonical, replace_newer=replace_newer)
    except OSError:
        return (
            CapabilityEntry(
                status=CapabilityStatus.NEEDS_REPAIR,
                last_check_fail_iso=_now_iso(),
            ),
            ["skills-materialize-failed"],
        )
    for skill_name in BASELINE_SKILL_NAMES:
        _materialize_canonical_skill(canonical, skill_name)
    canonical_prune = _prune_removed_baseline_skills(
        canonical, finish_swaps=finish_swaps, replace_newer=replace_newer
    )
    prune_failures = _prune_failure_codes(canonical_prune)
    removed_targets = set(canonical_prune.removed_paths)
    sibling_failures: list[str] = []
    siblings: tuple[ProjectAgentSkillRoot, ...] = project_sibling_skill_roots(workspace_root)
    for sibling in siblings:
        sibling_root = sibling.resolve(workspace_root)
        if _takes_no_mirror(sibling_root, canonical):
            continue
        sibling_root.mkdir(parents=True, exist_ok=True)
        sibling_prune = _prune_removed_baseline_skills(
            sibling_root,
            removed_targets=frozenset(removed_targets),
            replace_newer=replace_newer,
            finish_swaps=finish_swaps,
        )
        removed_targets.update(sibling_prune.removed_paths)
        sibling_failures.extend(_prune_failure_codes(sibling_prune))
        for skill_name in BASELINE_SKILL_NAMES:
            failure = _materialize_project_sibling_dir(
                sibling_dir=sibling_root / skill_name,
                canonical_root=canonical,
                skill_name=skill_name,
                replace_newer=replace_newer,
            )
            if failure is not None:
                sibling_failures.append(failure)
    failures = _dedupe_failure_codes([*unknown_failures, *prune_failures, *sibling_failures])
    if failures:
        return (
            CapabilityEntry(
                status=CapabilityStatus.NEEDS_REPAIR,
                last_check_fail_iso=_now_iso(),
            ),
            failures,
        )
    return (
        CapabilityEntry(
            status=CapabilityStatus.INSTALLED_HEALTHY,
            last_check_ok_iso=_now_iso(),
        ),
        [],
    )


def _resolve_within_workspace(path: Path, workspace_root: Path) -> Path | None:
    try:
        workspace_resolved = workspace_root.resolve(strict=False)
        path_resolved = path.resolve(strict=False)
    except OSError:
        return None
    if path_resolved == workspace_resolved:
        return path_resolved
    try:
        path_resolved.relative_to(workspace_resolved)
    except ValueError:
        return None
    return path_resolved


def _project_root_outside_workspace(
    workspace_root: Path,
) -> str | None:
    canonical = project_skill_root(workspace_root)
    if _resolve_within_workspace(canonical, workspace_root) is None:
        return "skills-outside-workspace-canonical"
    for sibling in project_sibling_skill_roots(workspace_root):
        sibling_root = sibling.resolve(workspace_root)
        if _resolve_within_workspace(sibling_root, workspace_root) is None:
            segment = "/".join(sibling.path_segments)
            return f"skills-outside-workspace-{segment}"
    return None


def _project_skills_need_install(workspace_root: Path) -> bool:
    reasons: list[str] = []
    _collect_project_skills_reasons(workspace_root, reasons)
    return bool(reasons)


def _collect_project_skills_reasons(workspace_root: Path, reasons: list[str]) -> None:
    if _project_root_outside_workspace(workspace_root) is not None:
        reasons.append("root-outside-workspace")
    canonical = project_skill_root(workspace_root)
    if not canonical.is_dir():
        reasons.append("canonical-not-directory")
        return
    if not _root_metadata_valid(canonical):
        reasons.append("canonical-metadata-invalid")
    for name in BASELINE_SKILL_NAMES:
        if not (canonical / name / "SKILL.md").exists():
            reasons.append(f"canonical-skill-missing-{name}")
            continue
        if not _root_skill_marker_valid(canonical, name):
            reasons.append(f"canonical-marker-invalid-{name}")
    reasons.extend(
        f"canonical-retired-managed-{name}" for name in _retired_managed_entry_names(canonical)
    )
    canonical_resolved = canonical.resolve()
    for sibling in project_sibling_skill_roots(workspace_root):
        sibling_root = sibling.resolve(workspace_root)
        if _takes_no_mirror(sibling_root, canonical):
            continue
        for name in BASELINE_SKILL_NAMES:
            sibling_dir = sibling_root / name
            if not sibling_dir.is_symlink():
                reasons.append(f"sibling-not-symlink-{sibling.agent}-{name}")
                continue
            canonical_target = (canonical_resolved / name).resolve()
            if sibling_dir.resolve() != canonical_target:
                reasons.append(f"sibling-wrong-target-{sibling.agent}-{name}")
        reasons.extend(
            f"sibling-retired-managed-{sibling.agent}-{name}"
            for name in _retired_managed_entry_names(sibling_root)
        )


def _retired_managed_entry_names(root: Path) -> list[str]:
    names: list[str] = []
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return names
    for entry in entries:
        if entry.name in BASELINE_SKILL_NAMES:
            continue
        if entry.is_symlink() or not entry.is_dir():
            continue
        if classify_entry(entry) is not Ownership.MANAGED:
            continue
        names.append(entry.name)
    return names


def _root_metadata_valid(resolved: Path) -> bool:
    metadata = resolved / "metadata.json"
    if not metadata.exists():
        return False
    try:
        on_disk_raw: object = json.loads(metadata.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return isinstance(on_disk_raw, dict)


def _root_skill_marker_valid(resolved: Path, name: str) -> bool:
    if classify_entry(resolved / name) is Ownership.NEWER:
        return True
    marker = resolved / name / _MANAGED_MARKER
    skill_file = resolved / name / "SKILL.md"
    if not marker.exists() or not skill_file.exists():
        return False
    try:
        recorded_raw: object = json.loads(marker.read_text(encoding="utf-8"))
        actual_hash = hashlib.sha256(skill_file.read_bytes()).hexdigest()
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(recorded_raw, dict):
        return False
    recorded = cast("dict[str, object]", recorded_raw)
    expected_hash = _compute_skill_hash(name)
    return (
        recorded.get("managed_by") == "ralph-workflow"
        and recorded.get("installed_content_sha256") == expected_hash
        and actual_hash == expected_hash
        and recorded_text_number(recorded) == own_text_number(name)
    )


def outdated_skill_root() -> Path | None:
    for root in agent_skill_roots():
        resolved = root.resolve()
        if not _root_metadata_valid(resolved):
            return resolved
        if not all(_root_skill_marker_valid(resolved, name) for name in BASELINE_SKILL_NAMES):
            return resolved
    return None


def newer_skills_notice(workspace_root: Path) -> str | None:
    roots = (
        project_skill_root(workspace_root),
        *(
            sibling.resolve(workspace_root)
            for sibling in project_sibling_skill_roots(workspace_root)
        ),
        *(root.resolve() for root in agent_skill_roots()),
    )
    newer = next((root for root in roots if newer_entry_in(root)), None)
    if newer is None:
        return None
    return (
        f"The skills in {newer} come from a newer Ralph Workflow and stay as they are. Update this "
        f"version, or run `{started_command('--force-init-skills')}` to replace them."
    )


def check_skills_update_available() -> bool:
    return outdated_skill_root() is not None


__all__ = [
    "ProjectSkillInstallOutcome",
    "_collect_project_skills_reasons",
    "_conflicting_sibling_dirs",
    "_dirty_tracked_paths",
    "_is_the_same",
    "_mirror_baseline_skills_to_siblings",
    "_mirror_skill_to_sibling_root",
    "_project_root_outside_workspace",
    "_project_skills_need_install",
    "_prune_removed_baseline_skills",
    "_resolve_within_workspace",
    "_retired_managed_entry_names",
    "_skill_sync_written_paths",
    "check_skills_update_available",
    "install_baseline_skills",
    "install_project_baseline_skills",
    "install_project_baseline_skills_with_diff",
    "newer_skills_notice",
    "outdated_skill_root",
]
