from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from ralph.git.subprocess_runner import run_git
from ralph.project_policy import validators
from ralph.project_policy.verify_command import UNRUNNABLE_VERIFY_COMMAND_ID
from ralph.workspace.fs import FsWorkspace

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.language_detector.models import ProjectStack
    from ralph.pipeline.state import PipelineState
    from ralph.project_policy.models import ReadinessResult


def _git(root: Path, *args: str) -> str:
    result = run_git(args, cwd=root, label="policy-resume:read-head")
    if result.returncode != 0:
        raise RuntimeError(f"git could not read the committed files: {result.stderr.strip()}")
    return result.stdout


class CommittedWorkspace(FsWorkspace):
    def __init__(self, root: Path, uncommitted: frozenset[str]) -> None:
        super().__init__(root)
        self._uncommitted = uncommitted
        listing = _git(root, "ls-tree", "-r", "-z", "--name-only", "HEAD")
        self._committed = uncommitted.intersection(listing.split("\0"))

    def _uncommitted_name(self, path: str) -> str | None:
        for place in (self._lexical_path(path), self._abs(path).resolve()):
            if place.is_relative_to(self.root):
                name = place.relative_to(self.root).as_posix()
                if name in self._uncommitted:
                    return name
        return None

    def _committed_below(self, path: str) -> list[str]:
        prefix = f"{self._lexical_path(path).relative_to(self.root).as_posix()}/"
        return [name.removeprefix(prefix) for name in self._committed if name.startswith(prefix)]

    def read(self, path: str) -> str:
        name = self._uncommitted_name(path)
        if name is None:
            return super().read(path)
        if name not in self._committed:
            raise FileNotFoundError(path)
        return _git(self.root, "show", f"HEAD:{name}")

    def exists(self, path: str) -> bool:
        name = self._uncommitted_name(path)
        if name is not None:
            return name in self._committed
        return super().exists(path) or bool(self._committed_below(path))

    def is_dir(self, path: str) -> bool:
        return super().is_dir(path) or bool(self._committed_below(path))

    def list_dir(self, path: str) -> list[str]:
        here = [
            entry
            for entry in super().list_dir(path)
            if self._uncommitted_name(f"{path}/{entry}") is None
        ]
        return sorted({*here, *(name.split("/", 1)[0] for name in self._committed_below(path))})


def gaps_that_wait(
    result: ReadinessResult,
    state: PipelineState | None,
    root: Path,
    stack: ProjectStack,
    uncommitted: frozenset[str],
) -> str:
    if state is None or state.phase == state.policy_entry_phase:
        return ""
    if not result.requires_remediation():
        return ""
    blocking = {(gap.requirement_id, gap.path): None for gap in result.findings if gap.blocking}
    gaps = [key for key in blocking if key[0] != UNRUNNABLE_VERIFY_COMMAND_ID]
    check_cannot_run = len(gaps) < len(blocking)
    try:
        committed = validators.validate_readiness(
            CommittedWorkspace(root, uncommitted), stack, uncommitted_additions=False
        )
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("the committed policy could not be checked on its own: {}", exc)
        return ""
    if any((finding.requirement_id, finding.path) in gaps for finding in committed):
        return ""
    named = ", ".join(f"{name} ({path})" for name, path in gaps)
    return (
        "project-policy-readiness: no policy round, because the committed policy does not have "
        f"these gaps; they come from uncommitted changes. The run resumes in {state.phase}, so "
        f"they wait for the next start in planning, or a fresh start: {named}"
        + (". The project check that cannot run waits as well" if check_cannot_run else "")
    )


__all__ = ["CommittedWorkspace", "gaps_that_wait"]
