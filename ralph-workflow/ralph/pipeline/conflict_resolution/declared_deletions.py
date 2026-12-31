from __future__ import annotations

import contextlib
import hashlib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.git.git_call_policy import GIT_CALL_FAILURES
from ralph.git.merge import conflict_stage_entries
from ralph.git.subprocess_runner import run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed
from ralph.pipeline.conflict_resolution.deletion_entry import (
    MAIN_SIDES,
    empty_declaration,
    parse_declaration,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence
    from pathlib import Path

    from ralph.pipeline.conflict_resolution.deletion_entry import DeletionEntry

DECLARATION_PATH: Final[str] = ".agent/tmp/conflict_deletions.json"


@dataclass(frozen=True)
class DeclaredDeletions:
    root: Path
    stop: str
    blobs: Mapping[str, Mapping[int, str]]
    files: frozenset[str]
    kept: dict[str, DeletionEntry] = field(default_factory=dict)

    def judge(self, paths: Sequence[str]) -> tuple[dict[str, DeletionEntry], dict[str, str]]:
        deleted = [path for path in paths if path in self.blobs and not (self.root / path).exists()]
        for path in [path for path in self.kept if (self.root / path).exists()]:
            del self.kept[path]
        if not deleted:
            return {}, {}
        declared: dict[str, DeletionEntry] = {}
        missing = "it has no entry"
        try:
            declared = parse_declaration(
                (self.root / DECLARATION_PATH).read_text(encoding="utf-8"), stop=self.stop
            )
        except FileNotFoundError:
            missing = "the declaration file is gone"
        except KeyError as exc:
            missing = f"the declaration has no field {exc}"
        except (OSError, TypeError, ValueError) as exc:
            missing = f"the declaration cannot be used: {exc}"
        accepted: dict[str, DeletionEntry] = {}
        refused: dict[str, str] = {}
        for path in deleted:
            entries = [entries[path] for entries in (declared, self.kept) if path in entries]
            problems = [entry.problem(self.root, self.files) for entry in entries]
            if "" in problems:
                accepted[path] = entries[problems.index("")]
            else:
                refused[path] = problems[0] if problems else missing
        self.kept.update(accepted)
        return accepted, refused


def open_declaration(
    root: Path, conflicted: Sequence[str], *, decided_by_presence: Collection[str]
) -> DeclaredDeletions | None:
    path = root / DECLARATION_PATH
    try:
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
        blobs = {
            name: {stage: blob for stage, (_mode, blob) in stages.items()}
            for name, stages in conflict_stage_entries(root, conflicted).items()
            if name not in decided_by_presence and all(side in stages for side in MAIN_SIDES)
        }
        if not blobs:
            return None
        listed = run_git(
            ("ls-files", "-z", "--cached", "--others", "--exclude-standard"),
            cwd=root,
            label="git-conflict-project-files",
        )
        if listed.returncode != 0:
            raise OSError("git could not list the project files")
        files = frozenset(listed.stdout.split("\0")) - {""}
        listing = "\n".join(
            f"{name}\0{stage}\0{blob}"
            for name, stages in sorted(blobs.items())
            for stage, blob in sorted(stages.items())
        )
        stop = hashlib.sha256(listing.encode("utf-8", "surrogateescape")).hexdigest()[:16]
        DEFAULT_FILE_BACKEND.mkdir(path.parent, parents=True, exist_ok=True)
        write_text_if_changed(DEFAULT_FILE_BACKEND, path, empty_declaration(stop))
    except GIT_CALL_FAILURES as exc:
        logger.warning(
            "The file for declaring deletions could not be prepared, so no deletion counts as "
            "declared in this conflict: {}",
            exc,
        )
        return None
    return DeclaredDeletions(root=root, stop=stop, blobs=blobs, files=files)


__all__ = ["DECLARATION_PATH", "DeclaredDeletions", "open_declaration"]
