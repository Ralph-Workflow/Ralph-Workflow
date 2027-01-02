from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Final, cast

from git import GitCommandError, InvalidGitRepositoryError, NoSuchPathError, Repo
from loguru import logger

from ralph.agents.system_clock import SystemClock
from ralph.git.changes_unknown_error import ChangesUnknownError
from ralph.git.git_command_queue import route_git_method
from ralph.git.hardening import parse_porcelain_z
from ralph.git.listing_answers import WITH_A_HEADER, changes_in

if TYPE_CHECKING:
    from ralph.agents.clock import Clock

_STATUS_ARGS: tuple[str, ...] = ("--porcelain", "-z", "--untracked-files=all")
_ASK_AGAIN_AFTER_SECONDS: Final = (0.5, 2.0)
_REASON_LENGTH: Final = 200


def _porcelain_z_paths(raw: str) -> list[str]:
    paths: list[str] = []
    for entry in parse_porcelain_z(raw):
        paths.append(entry.path)
        if entry.rename_source is not None:
            paths.append(entry.rename_source)
    return [path for path in paths if path]


def path_in_scope(path: str, scopes: tuple[str, ...]) -> bool:
    return any(path.startswith(scope) if scope.endswith("/") else path == scope for scope in scopes)


def _list_dirty_paths(repo: Repo, scope: str) -> list[str]:
    raw = cast(
        "str",
        route_git_method(
            repo,
            "status",
            (*_STATUS_ARGS, "--", scope),
        ),
    )
    return sorted({path for path in _porcelain_z_paths(raw) if path_in_scope(path, (scope,))})


def _changes_git_names(repo: Repo) -> frozenset[str]:
    raw: object = route_git_method(repo, "status", (*_STATUS_ARGS, *WITH_A_HEADER))
    changes = changes_in(raw) if isinstance(raw, str) else None
    if changes is None:
        raise ChangesUnknownError("the answer is empty or cut off")
    return frozenset(_porcelain_z_paths(changes))


def list_dirty_paths(repo_root: Path | str, *, clock: Clock | None = None) -> frozenset[str]:
    pauses = clock or SystemClock()
    try:
        opened = Repo(Path(repo_root), search_parent_directories=False)
    except (InvalidGitRepositoryError, NoSuchPathError) as exc:
        logger.debug("no changes are listed, because there is no repository ({})", exc)
        return frozenset()
    with opened as repo:
        repo.git.update_environment(GIT_OPTIONAL_LOCKS="0")
        reasons: list[str] = []
        for pause in (0.0, *_ASK_AGAIN_AFTER_SECONDS):
            pauses.sleep(pause)
            try:
                return _changes_git_names(repo)
            except (GitCommandError, OSError, RuntimeError, ValueError) as exc:
                reasons.append(" ".join(str(exc).split())[:_REASON_LENGTH])
    raise ChangesUnknownError(
        f"`git status` gave no usable answer {len(reasons)} times in {repo_root}: {reasons[-1]}"
    )


def snapshot_dirty_paths_strict(repo_root: Path | str) -> frozenset[str] | None:
    try:
        repo = Repo(Path(repo_root), search_parent_directories=False)
        raw: object = route_git_method(
            repo,
            "status",
            (*_STATUS_ARGS, *WITH_A_HEADER),
        )
    except (InvalidGitRepositoryError, GitCommandError, OSError) as exc:
        logger.debug("could not snapshot the working tree strictly ({}); reporting None", exc)
        return None
    changes = changes_in(raw) if isinstance(raw, str) else None
    return None if changes is None else frozenset(_porcelain_z_paths(changes))
