from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
import threading
import time
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Final, Literal

if sys.platform != "win32":
    import fcntl

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from concurrent.futures import ThreadPoolExecutor
    from typing import Protocol

    from ralph.git._lock_holder_check import LockVerdict

    class LivenessProbeFn(Protocol):
        def __call__(
            self,
            lock_path: Path,
            gitdir: Path,
        ) -> LockVerdict | LockHolderCheck: ...


from git.exc import GitCommandError
from loguru import logger

from ralph.git._lock_holder_check import LockHolderCheck
from ralph.git._lock_identity import LockIdentity
from ralph.git._lock_liveness import (
    _HOST_INIT_MAX_START_S,
    _PROBE_MAX_WORKERS,
    _PROBE_THREAD_NAME_PREFIX,
    _PROBE_TIMEOUT_S,
    PROBE_MAX_WORKERS,
    ProbeExecutorStatus,
    _combine_verdicts,
    _get_probe_executor,
    _normalize_external_liveness,
    _not_host_pid_namespace,
    _pid1_started_at_boot,
    _probe_pool,
    _reset_probe_executor,
    _resolve_repo_identity,
    _scan_proc,
    probe_executor_status,
    probe_pool_capacity,
    reset_probe_executor,
)
from ralph.git._lock_paths import (
    _CONFIG_LOCK_PATTERN,
    _GIT_DIR_MARKERS,
    _KNOWN_GIT_LOCK_NAMES,
    _LOCK_FAILURE_MARKERS,
    _LOCK_PATH_PATTERN,
    _STRUCTURAL_LOCK_DIRS,
    _gitdir_for_lock,
    _is_inside_git_dir,
    _is_ralph_lock,
    _lock_base_dir,
    _lock_path_is_reapable,
    _parse_lock_path_from_error,
    _walk_locks,
    find_git_dirs,
    git_dirs_from_git_dir,
    git_lock_candidates,
    is_lock_failure,
    names_a_lock_file,
)
from ralph.git._lock_proc_inspect import (
    _GIT_OPTS_WITH_ARG,
    _INFRASTRUCTURE_DAEMONS,
    _READ_ONLY_GIT_SUBCOMMANDS,
    _UNPROVABLE_LOCK_CEILING_S,
    LOCK_ONLY_GIT_TAKES,
    _can_rule_out_non_git_process,
    _check_git_liveness,
    _check_pid_liveness,
    _cmdline_targets_repo,
    _fd_path_is_lock,
    _git_subcommand,
    _is_dead_process_os_error,
    _is_git_process,
    _is_infrastructure_daemon,
    _is_unreadable_os_error,
    _list_pids,
    _non_git_touches_repo,
    _pid_has_gitdir_environ,
    _pid_holds_lock_fd,
    _pid_in_repo_cwd,
    _read_proc_status,
    _resolve_environ_gitdir,
    _rule_out_unreadable,
    _scan_lock_fd_holders,
)
from ralph.git._lock_verdict_memo import (
    HeldLock,
    held_locks_of_this_tick,
    lock_verdicts_of_one_tick,
)
from ralph.git.errors import GitOperationError
from ralph.timeout_defaults import GIT_SUBPROCESS_TIMEOUT_SECONDS, GIT_TERMINATE_GRACE_SECONDS

_STALE_GIT_LOCK_AGE_SECONDS = 10.0
_STALE_LOCK_PROBE_TIMEOUT_S = 10.0
_STALE_LOCK_PROBE_AGE_DIVISOR_S = 300.0
_LOCK_ONLY_GIT_TAKES_PROBE_TIMEOUT_S = 3.0
_LIVE_HOLDER_PATIENCE_S = GIT_SUBPROCESS_TIMEOUT_SECONDS + GIT_TERMINATE_GRACE_SECONDS
LIVE_HOLDER_PATIENCE_S: Final[float] = _LIVE_HOLDER_PATIENCE_S
_LIVE_HOLDER_POLL_S = 3.0
LIVE_HOLDER_POLL_S: Final[float] = _LIVE_HOLDER_POLL_S
_UNPROVEN_HOLDER_PATIENCE_S = 1.0


_LOCK_BACKOFF_S: tuple[float, ...] = (0.2, 0.5, 1.0)
LOCK_BACKOFF_S: tuple[float, ...] = _LOCK_BACKOFF_S

_sleep_fn: Callable[[float], None] = time.sleep


def _probe_lsof_fuser(lock: Path, timeout: float) -> Literal["live", "dead", "unknown"]:
    lsof_bin = shutil.which("lsof") or "/usr/bin/lsof"
    try:
        result = subprocess.run(
            [lsof_bin, "-F", "pL", str(lock)],
            timeout=timeout,
            capture_output=True,
            check=False,
        )
        if result.returncode == 0 and b"p" in result.stdout:
            return "live"
        if result.returncode == 1:
            return "dead"
    except (OSError, subprocess.TimeoutExpired, PermissionError):
        pass

    fuser_bin = shutil.which("fuser") or "/usr/bin/fuser"
    try:
        result = subprocess.run(
            [fuser_bin, str(lock)],
            timeout=timeout,
            capture_output=True,
            check=False,
        )
        if result.returncode == 0:
            return "live"
        if result.returncode == 1:
            return "dead"
    except (OSError, subprocess.TimeoutExpired, PermissionError):
        pass

    return "unknown"


def _probe_lock_holder(
    lock_path: Path | str,
    gitdir: Path | str,
    gitdir_common: Path | str | None = None,
    *,
    probe_timeout_s: float,
    effective_proc_root: Path,
    probe_lsof_fuser_fn: Callable[[Path, float], Literal["live", "dead", "unknown"] | bool] | None,
    executor: ThreadPoolExecutor | None,
    blockers: list[int],
    held: HeldLock | None,
) -> LockHolderCheck:
    lsof_fuser = probe_lsof_fuser_fn if probe_lsof_fuser_fn is not None else _probe_lsof_fuser

    probe_start = time.monotonic()

    def _probe() -> Literal["live", "dead", "unknown"]:
        try:
            (
                lock,
                live_cwds,
                common_worktrees_dir,
                gitdir_bytes,
                gitdir_common_bytes,
            ) = _resolve_repo_identity(lock_path, gitdir, gitdir_common)
        except OSError as exc:
            if time.monotonic() - probe_start < probe_timeout_s:
                with suppress(Exception):
                    logger.debug(
                        "Lock liveness probe returning 'unknown' for {}: failed to resolve "
                        "repository identity ({}: {}); refusing to unlink without proven "
                        "negative liveness",
                        lock_path,
                        type(exc).__name__,
                        exc,
                    )
            return "unknown"

        try:
            lock_stat: os.stat_result | None = lock.stat()
        except OSError:
            lock_stat = None

        if (
            held is not None
            and lock_stat is not None
            and _still_held(
                held,
                effective_proc_root,
                lock,
                live_cwds,
                common_worktrees_dir,
                gitdir_bytes,
                gitdir_common_bytes,
                lock_stat=lock_stat,
                deadline=probe_start + probe_timeout_s,
            )
        ):
            return held.verdict

        proc_status = _scan_proc(
            effective_proc_root,
            lock,
            live_cwds,
            common_worktrees_dir,
            gitdir_bytes,
            gitdir_common_bytes,
            lock_stat=lock_stat,
            deadline=probe_start + probe_timeout_s,
            blockers=blockers,
        )
        if (
            proc_status == "dead"
            and effective_proc_root == Path("/proc")
            and _not_host_pid_namespace()
        ):
            proc_status = "unknown"
        if proc_status == "live":
            return "live"
        if proc_status == "dead":
            return "dead"

        remaining_s = probe_start + probe_timeout_s - time.monotonic()
        external: Literal["live", "dead", "unknown"] = "unknown"
        if (
            effective_proc_root == Path("/proc") or probe_lsof_fuser_fn is not None
        ) and remaining_s > 0:
            external = _normalize_external_liveness(lsof_fuser(lock, remaining_s))
        verdict = _combine_verdicts(proc_status, external, has_proc=effective_proc_root.exists())
        if verdict != proc_status:
            blockers.clear()
        if verdict == "unknown" and time.monotonic() - probe_start < probe_timeout_s:
            platform_reason = (
                "/proc scan could not rule out every process (an uninspectable "
                "process older than the lock may hold it)"
                if effective_proc_root.exists()
                else "no /proc scan succeeded"
            )
            with suppress(Exception):
                logger.debug(
                    "Lock liveness probe returning 'unknown' for {}: {}; refusing to "
                    "unlink without proven negative liveness",
                    lock_path,
                    platform_reason,
                )
        return verdict

    active_executor = executor if executor is not None else _get_probe_executor()
    future = active_executor.submit(_probe)
    try:
        verdict = future.result(timeout=probe_timeout_s)
        ran_out = verdict == "unknown" and time.monotonic() - probe_start >= probe_timeout_s
        return LockHolderCheck(verdict, probe_timeout_s if ran_out else None)
    except TimeoutError:
        logger.debug(
            "Lock liveness probe returning 'unknown' for {}: probe exceeded "
            "{}s budget; refusing to unlink without proven negative liveness",
            lock_path,
            probe_timeout_s,
        )
        with suppress(AttributeError):
            future.cancel()
        return LockHolderCheck("unknown", probe_timeout_s)
    except (
        OSError,
        RuntimeError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        LookupError,
    ) as exc:
        logger.warning(
            "Lock liveness probe returning 'unknown' for {}: probe raised "
            "{}: {}; refusing to unlink without proven negative liveness",
            lock_path,
            type(exc).__name__,
            exc,
        )
        with suppress(AttributeError):
            future.cancel()
        return LockHolderCheck("unknown")


def _still_held(
    held: HeldLock,
    proc_root: Path,
    lock: Path,
    live_cwds: set[Path],
    common_worktrees_dir: Path,
    gitdir_bytes: bytes,
    gitdir_common_bytes: bytes,
    *,
    lock_stat: os.stat_result,
    deadline: float,
) -> bool:
    lock_resolved = str(lock.resolve())
    return any(
        time.monotonic() >= deadline
        or _check_pid_liveness(
            proc_root,
            str(pid),
            lock_resolved,
            live_cwds,
            common_worktrees_dir,
            gitdir_bytes,
            gitdir_common_bytes,
            lock_stat.st_uid,
            (lock_stat.st_dev, lock_stat.st_ino),
            lock_stat.st_mtime,
        )
        == held.verdict
        for pid in held.pids
    )


def _stale_probe_timeout_s(age_seconds: float) -> float:
    return min(
        _STALE_LOCK_PROBE_TIMEOUT_S,
        max(_PROBE_TIMEOUT_S, age_seconds / _STALE_LOCK_PROBE_AGE_DIVISOR_S),
    )


def _probe_timeout_for(lock_path: Path) -> float:
    try:
        by_age = _stale_probe_timeout_s(time.time() - lock_path.stat().st_mtime)
    except OSError:
        return _PROBE_TIMEOUT_S
    if lock_path.name == LOCK_ONLY_GIT_TAKES:
        return max(by_age, _LOCK_ONLY_GIT_TAKES_PROBE_TIMEOUT_S)
    return by_age


def check_lock_holder(
    lock_path: Path | str,
    gitdir: Path | str,
    gitdir_common: Path | str | None = None,
    *,
    probe_timeout_s: float | None = None,
    proc_root: Path | None = None,
    _proc_root: Path = Path("/proc"),
    probe_lsof_fuser_fn: Callable[[Path, float], Literal["live", "dead", "unknown"] | bool]
    | None = None,
    executor: ThreadPoolExecutor | None = None,
) -> LockHolderCheck:
    effective_proc_root = proc_root if proc_root is not None else _proc_root
    lock = Path(lock_path)
    held_locks = held_locks_of_this_tick()
    identity = _lock_identity(lock) if held_locks is not None else None
    scope = (lock, str(gitdir), str(gitdir_common), effective_proc_root)
    held = held_locks.get(scope) if held_locks is not None else None
    if held is not None and held.identity != identity:
        held = None
    blockers: list[int] = []
    check = _probe_lock_holder(
        lock,
        gitdir,
        gitdir_common,
        probe_timeout_s=(
            probe_timeout_s if probe_timeout_s is not None else _probe_timeout_for(lock)
        ),
        effective_proc_root=effective_proc_root,
        probe_lsof_fuser_fn=probe_lsof_fuser_fn,
        executor=executor,
        blockers=blockers,
        held=held,
    )
    verdict = check.verdict
    if held_locks is not None and identity is not None and verdict != "dead" and blockers:
        pids = tuple(blockers) if verdict == "unknown" else (blockers[-1],)
        held_locks[scope] = HeldLock(identity=identity, verdict=verdict, pids=pids)
    return check


def _lock_has_no_live_holder(
    lock_path: Path | str,
    gitdir: Path | str,
    gitdir_common: Path | str | None = None,
    *,
    probe_timeout_s: float | None = None,
    proc_root: Path | None = None,
    _proc_root: Path = Path("/proc"),
    probe_lsof_fuser_fn: Callable[[Path, float], Literal["live", "dead", "unknown"] | bool]
    | None = None,
    executor: ThreadPoolExecutor | None = None,
) -> Literal["live", "dead", "unknown"]:
    return check_lock_holder(
        lock_path,
        gitdir,
        gitdir_common,
        probe_timeout_s=probe_timeout_s,
        proc_root=proc_root,
        _proc_root=_proc_root,
        probe_lsof_fuser_fn=probe_lsof_fuser_fn,
        executor=executor,
    ).verdict


lock_has_no_live_holder = _lock_has_no_live_holder


def _lock_identity(lock_path: Path) -> LockIdentity | None:
    try:
        with lock_path.open("rb") as handle:
            st = os.fstat(handle.fileno())
            content = handle.read()
    except OSError:
        return None
    return LockIdentity(
        device=st.st_dev,
        inode=st.st_ino,
        changed_ns=st.st_ctime_ns,
        modified_ns=st.st_mtime_ns,
        size=st.st_size,
        content=content,
    )


def _recover_stale_git_lock(
    operation: str,
    error: Exception,
    *,
    liveness_fn: LivenessProbeFn | None = None,
    now_fn: Callable[[], float] | None = None,
) -> bool:
    lock_path = _parse_lock_path_from_error(str(error))
    if lock_path is None:
        return False
    return _reap_stale_lock(operation, lock_path, liveness_fn=liveness_fn, now_fn=now_fn)


recover_stale_git_lock = _recover_stale_git_lock


def _stale_age_or_none(
    operation: str,
    lock_path: Path,
    *,
    now_fn: Callable[[], float] | None = None,
) -> float | None:
    now = now_fn() if now_fn is not None else time.time()
    age_seconds = now - lock_path.stat().st_mtime
    if age_seconds < _STALE_GIT_LOCK_AGE_SECONDS:
        logger.debug(
            "Refusing to auto-unlink git lock for {} (path={}, age={:.1f}s < {}s); "
            "too young to be proven stale.",
            operation,
            lock_path,
            age_seconds,
            _STALE_GIT_LOCK_AGE_SECONDS,
        )
        return None
    return age_seconds


class _ReapThreadLock:
    __slots__ = ()
    _lock: ClassVar[threading.Lock | None] = None

    @classmethod
    def get(cls) -> threading.Lock:
        existing = cls._lock
        if existing is not None:
            return existing
        created = threading.Lock()
        cls._lock = created
        return created


def _flock(fd: int, *, exclusive: bool) -> None:
    if sys.platform != "win32":
        fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_UN)


@contextlib.contextmanager
def _reap_mutex(ralph_dir: Path) -> Iterator[None]:
    with _ReapThreadLock.get():
        ralph_dir.mkdir(parents=True, exist_ok=True)
        p = ralph_dir / "reap.mutex"
        with p.open("a+b") as handle:
            _flock(handle.fileno(), exclusive=True)
            try:
                yield
            finally:
                _flock(handle.fileno(), exclusive=False)


def _unlink_if_unchanged(lock_path: Path, probed_identity: LockIdentity | None) -> bool:
    if probed_identity is None:
        return False
    ralph_dir = _gitdir_for_lock(lock_path) / "ralph"
    with _reap_mutex(ralph_dir):
        if _lock_identity(lock_path) != probed_identity:
            return False
        aside = ralph_dir / f"reap-{os.getpid()}-{time.time_ns()}"
        lock_path.rename(aside)
        moved = _lock_identity(aside)
        if moved is not None and moved.is_the_renamed(probed_identity):
            aside.unlink()
            return True
        with suppress(OSError):
            os.link(aside, lock_path)
        aside.unlink(missing_ok=True)
        return False


def _precheck_lock(operation: str, lock_path: Path) -> bool | None:
    if not _lock_path_is_reapable(lock_path):
        logger.warning("Refusing to touch {}: not a reapable git lock path.", lock_path)
        return False
    if not lock_path.exists():
        logger.warning(
            "Retrying {} after transient git lock contention; lock path already disappeared: {}",
            operation,
            lock_path,
        )
        return True
    return None


def _reap_stale_lock(
    operation: str,
    lock_path: Path,
    *,
    liveness_fn: LivenessProbeFn | None = None,
    gitdir: Path | None = None,
    gitdir_common: Path | None = None,
    now_fn: Callable[[], float] | None = None,
) -> bool:
    gone_or_refused = _precheck_lock(operation, lock_path)
    if gone_or_refused is not None:
        return gone_or_refused

    try:
        age_seconds = _stale_age_or_none(operation, lock_path, now_fn=now_fn)
        if age_seconds is None:
            return False
        probed_identity = _lock_identity(lock_path)
        resolved_gitdir = gitdir if gitdir is not None else _gitdir_for_lock(lock_path)
        if liveness_fn is not None:
            found = liveness_fn(lock_path, resolved_gitdir)
            check = found if isinstance(found, LockHolderCheck) else LockHolderCheck(found)
        else:
            check = check_lock_holder(lock_path, resolved_gitdir, gitdir_common)
        if check.verdict != "dead":
            logger.warning(
                "Refusing to auto-unlink git lock for {} (path={}, age={:.1f}s): {}. The lock "
                "stays, and the next git command that runs into it checks again.",
                operation,
                lock_path,
                age_seconds,
                check.describe(),
            )
            return False
        if not _unlink_if_unchanged(lock_path, probed_identity):
            logger.warning(
                "Refusing to auto-unlink git lock for {} (path={}): the lock changed "
                "while its liveness was being probed.",
                operation,
                lock_path,
            )
            return False
    except OSError:
        return False
    else:
        logger.warning(
            "Recovered stale git lock for {} by removing {} (liveness=dead)", operation, lock_path
        )
        return True


def reap_stale_locks(
    git_dir: Path,
    common_dir: Path | None = None,
    *,
    operation: str = "repair",
    include_sibling_worktrees: bool = True,
) -> list[Path]:
    removed: list[Path] = []
    for lock in git_lock_candidates(
        git_dir, common_dir, include_sibling_worktrees=include_sibling_worktrees
    ):
        if not lock.exists():
            continue
        if _reap_stale_lock(
            operation, lock, gitdir=_gitdir_for_lock(lock), gitdir_common=common_dir
        ):
            removed.append(lock)
    return removed


def reap_known_stale_locks(git_dir: Path, common_dir: Path | None, *, operation: str) -> int:
    removed = 0
    roots = [git_dir] if common_dir is None or common_dir == git_dir else [git_dir, common_dir]
    for root in roots:
        for name in _KNOWN_GIT_LOCK_NAMES:
            lock = root / name
            if lock.exists() and _reap_stale_lock(
                operation, lock, gitdir=git_dir, gitdir_common=common_dir
            ):
                removed += 1
    return removed


def _lock_holder_evidence(lock_path: Path) -> Literal["live", "dead", "unknown"]:
    try:
        age_seconds = time.time() - lock_path.stat().st_mtime
    except OSError:
        return "dead"
    if age_seconds < _STALE_GIT_LOCK_AGE_SECONDS:
        return "live"
    try:
        return _lock_has_no_live_holder(lock_path, _gitdir_for_lock(lock_path))
    except OSError:
        return "unknown"


def _holder_patience_s(evidence: Literal["live", "dead", "unknown"]) -> float:
    if evidence == "live":
        return _LIVE_HOLDER_PATIENCE_S
    if evidence == "dead":
        return 0.0
    return _UNPROVEN_HOLDER_PATIENCE_S


def retry_after_lock_failure(
    git_dir: Path,
    common_dir: Path | None,
    stderr: str,
    *,
    cwd: Path,
    operation: str,
    sleep: Callable[[float], None] | None = None,
) -> bool:
    pause = sleep if sleep is not None else _sleep_fn
    named = _parse_lock_path_from_error(stderr, base_dir=cwd)
    started = time.monotonic()
    while True:
        if reap_stale_locks(
            git_dir, common_dir, operation=operation, include_sibling_worktrees=False
        ):
            return True
        pending = [
            p
            for p in (
                [named]
                if named
                else git_lock_candidates(git_dir, common_dir, include_sibling_worktrees=False)
            )
            if p.exists()
        ]
        if not pending:
            return True
        evidence: dict[Path, Literal["live", "dead", "unknown"]] = {
            p: _lock_holder_evidence(p) for p in pending
        }
        if not any(value != "dead" for value in evidence.values()):
            return False
        patience_s = max(_holder_patience_s(value) for value in evidence.values())
        remaining_s = patience_s - (time.monotonic() - started)
        if remaining_s <= 0:
            logger.warning(
                "Git lock {} was not released during {} within {:.0f}s; ending the "
                "operation so the caller can retry.",
                pending[0],
                operation,
                patience_s,
            )
            return False
        pause(min(_LIVE_HOLDER_POLL_S, remaining_s))


def _find_lock_holder(lock_path: Path) -> str:
    if not lock_path.exists():
        return "unknown"
    lsof_bin = shutil.which("lsof") or "/usr/bin/lsof"
    try:
        result = subprocess.run(
            [lsof_bin, "-F", "p", str(lock_path)],
            timeout=_PROBE_TIMEOUT_S,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            for line in result.stdout.splitlines():
                if line.startswith("p") and line[1:].isdigit():
                    return f"PID {line[1:]}"
    except (OSError, subprocess.TimeoutExpired, PermissionError):
        pass

    fuser_bin = shutil.which("fuser") or "/usr/bin/fuser"
    try:
        result = subprocess.run(
            [fuser_bin, str(lock_path)],
            timeout=_PROBE_TIMEOUT_S,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            pid = result.stdout.strip().split()[0]
            if pid.isdigit():
                return f"PID {pid}"
    except (OSError, subprocess.TimeoutExpired, PermissionError):
        pass

    return "unknown"


def _run_git_operation_with_stale_lock_recovery[T](
    operation: str,
    action: Callable[[], T],
    *,
    recover_fn: Callable[[str, Exception], bool] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    holder_fn: Callable[[Path], str] | None = None,
    waitable_fn: Callable[[Path], bool] | None = None,
) -> T:
    retry = 0
    max_retries = len(_LOCK_BACKOFF_S)
    stale_recovered_retries = 0
    max_stale_recovered_retries = 3

    recover = recover_fn if recover_fn is not None else _recover_stale_git_lock
    sleep = sleep_fn if sleep_fn is not None else _sleep_fn
    find_holder = holder_fn if holder_fn is not None else _find_lock_holder
    slept_on_holder_s = 0.0
    holder_wait_started: float | None = None

    while True:
        try:
            return action()
        except (GitCommandError, GitOperationError) as exc:
            lock_path = _parse_lock_path_from_error(str(exc))
            if lock_path is None:
                raise

            if recover(operation, exc):
                stale_recovered_retries += 1
                if stale_recovered_retries <= max_stale_recovered_retries:
                    continue
                raise

            if retry >= max_retries:
                if holder_wait_started is None:
                    holder_wait_started = time.monotonic()
                waited_on_live_holder_s = max(
                    slept_on_holder_s, time.monotonic() - holder_wait_started
                )
                if waitable_fn is not None:
                    holder_patience_s = _LIVE_HOLDER_PATIENCE_S
                    holder_may_release = waitable_fn(lock_path)
                else:
                    evidence = _lock_holder_evidence(lock_path)
                    holder_patience_s = _holder_patience_s(evidence)
                    holder_may_release = evidence != "dead"
                remaining_s = holder_patience_s - waited_on_live_holder_s
                if remaining_s > 0 and lock_path.exists() and holder_may_release:
                    logger.warning(
                        "Git lock {} may be held by a live operation during {}; waiting "
                        "(waited {:.0f}s of {:.0f}s)",
                        lock_path,
                        operation,
                        waited_on_live_holder_s,
                        holder_patience_s,
                    )
                    pause_s = min(_LIVE_HOLDER_POLL_S, remaining_s)
                    sleep(pause_s)
                    slept_on_holder_s += pause_s
                    continue
                raise

            delay = _LOCK_BACKOFF_S[retry]
            retry += 1

            age_str = "unknown"
            if lock_path.exists():
                try:
                    age_seconds = time.time() - lock_path.stat().st_mtime
                    age_str = f"{age_seconds:.1f}s"
                except OSError:
                    pass

            holder_str = find_holder(lock_path)

            logger.warning(
                "Git lock contention during {} (lock={}, age={}, holder={}); "
                "retrying in {:.1f}s (retry {}/{})",
                operation,
                lock_path,
                age_str,
                holder_str,
                delay,
                retry,
                max_retries,
            )

            sleep(delay)


run_git_operation_with_stale_lock_recovery = _run_git_operation_with_stale_lock_recovery


__all__ = [
    "LIVE_HOLDER_PATIENCE_S",
    "LIVE_HOLDER_POLL_S",
    "LOCK_BACKOFF_S",
    "PROBE_MAX_WORKERS",
    "_CONFIG_LOCK_PATTERN",
    "_GIT_DIR_MARKERS",
    "_GIT_OPTS_WITH_ARG",
    "_HOST_INIT_MAX_START_S",
    "_INFRASTRUCTURE_DAEMONS",
    "_KNOWN_GIT_LOCK_NAMES",
    "_LOCK_BACKOFF_S",
    "_LOCK_FAILURE_MARKERS",
    "_LOCK_PATH_PATTERN",
    "_PROBE_MAX_WORKERS",
    "_PROBE_THREAD_NAME_PREFIX",
    "_PROBE_TIMEOUT_S",
    "_READ_ONLY_GIT_SUBCOMMANDS",
    "_STALE_GIT_LOCK_AGE_SECONDS",
    "_STALE_LOCK_PROBE_AGE_DIVISOR_S",
    "_STALE_LOCK_PROBE_TIMEOUT_S",
    "_STRUCTURAL_LOCK_DIRS",
    "_UNPROVABLE_LOCK_CEILING_S",
    "_UNPROVEN_HOLDER_PATIENCE_S",
    "ProbeExecutorStatus",
    "_ReapThreadLock",
    "_can_rule_out_non_git_process",
    "_check_git_liveness",
    "_check_pid_liveness",
    "_cmdline_targets_repo",
    "_combine_verdicts",
    "_fd_path_is_lock",
    "_find_lock_holder",
    "_flock",
    "_get_probe_executor",
    "_git_subcommand",
    "_gitdir_for_lock",
    "_holder_patience_s",
    "_is_dead_process_os_error",
    "_is_git_process",
    "_is_infrastructure_daemon",
    "_is_inside_git_dir",
    "_is_ralph_lock",
    "_is_unreadable_os_error",
    "_list_pids",
    "_lock_base_dir",
    "_lock_has_no_live_holder",
    "_lock_holder_evidence",
    "_lock_identity",
    "_lock_path_is_reapable",
    "_non_git_touches_repo",
    "_normalize_external_liveness",
    "_not_host_pid_namespace",
    "_parse_lock_path_from_error",
    "_pid1_started_at_boot",
    "_pid_has_gitdir_environ",
    "_pid_holds_lock_fd",
    "_pid_in_repo_cwd",
    "_precheck_lock",
    "_probe_lsof_fuser",
    "_probe_pool",
    "_read_proc_status",
    "_reap_mutex",
    "_reap_stale_lock",
    "_recover_stale_git_lock",
    "_reset_probe_executor",
    "_resolve_environ_gitdir",
    "_resolve_repo_identity",
    "_rule_out_unreadable",
    "_run_git_operation_with_stale_lock_recovery",
    "_scan_lock_fd_holders",
    "_scan_proc",
    "_sleep_fn",
    "_stale_age_or_none",
    "_stale_probe_timeout_s",
    "_unlink_if_unchanged",
    "_walk_locks",
    "check_lock_holder",
    "find_git_dirs",
    "git_dirs_from_git_dir",
    "git_lock_candidates",
    "is_lock_failure",
    "lock_has_no_live_holder",
    "lock_verdicts_of_one_tick",
    "names_a_lock_file",
    "probe_executor_status",
    "probe_pool_capacity",
    "reap_known_stale_locks",
    "reap_stale_locks",
    "recover_stale_git_lock",
    "reset_probe_executor",
    "retry_after_lock_failure",
    "run_git_operation_with_stale_lock_recovery",
]
