from __future__ import annotations

import errno
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from functools import partial
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, ClassVar, cast

from loguru import logger

from ralph.agents.idle_watchdog._workspace_change_kind import WorkspaceChangeKind
from ralph.agents.invoke._awareness_status import (
    current_status,
    live_fallback_status,
    unseen_changes_status,
)
from ralph.agents.invoke._callback_arity import (
    TWO_ARG_ARITY,
    VALID_CALLBACK_ARITIES,
    callback_arity,
)
from ralph.agents.invoke._observer_that_leaves_folders_out import (
    ObserverThatLeavesFoldersOut,
)
from ralph.agents.invoke._shared_awareness_publisher import ThrottledSidecarPublisher
from ralph.agents.invoke._workspace_change_coalescer import WorkspaceChangeCoalescer
from ralph.agents.invoke._workspace_seams import (
    WorkspaceWatchSeams,
    _CrossProcessWatchLockProtocol,
    _SharedWorkspaceWatch,
    bind_observer_queue,
    make_change_tracker,
    shared_workspace_key,
)
from ralph.agents.invoke.missed_workspace_changes import (
    MissedWorkspaceChanges,
    find_missed_changes,
)
from ralph.agents.invoke.watchdog_observer import (
    MAX_OBSERVER_RESTARTS,
    OBSERVER_HEALTH_INTERVAL_SECONDS,
    _WatchObserverProtocol,
    can_leave_folders_out,
    create_watchdog_observer,
    observer_has_dead_thread,
    observer_restart_delay_seconds,
)
from ralph.agents.watch_capacity import (
    CAPACITY_PROBE_BUDGET_SECONDS,
    PROCESS_WATCH_BUDGET,
    DirectoryCounter,
    call_within_budget,
    process_inotify_watch_count,
    refusal_to_watch,
)
from ralph.agents.watch_refusal import WatchRefusal, say_refusal_once
from ralph.workspace._cross_process_watch_lock import (
    CrossProcessWatchLock,
    WatchLockIOError,
)
from ralph.workspace._shared_awareness import (
    SharedAwarenessError,
    SharedAwarenessState,
    is_sidecar_path,
    remove_shared_awareness_sidecar,
    shared_awareness_for_workspace,
)
from ralph.workspace.awareness import awareness_for_workspace, release_workspace_awareness

_create_watchdog_observer = create_watchdog_observer

CrossProcessWatchLockProtocol = _CrossProcessWatchLockProtocol

if TYPE_CHECKING:
    from ralph.agents.invoke._handler_with_dispatch import _HandlerWithDispatch
    from ralph.agents.invoke._workspace_change_classifier import WorkspaceChangeClassifier

STOP_OBSERVER_BUDGET_SECONDS = 5.0

_MAX_WORKSPACE_CHANGED_FILES = 512
WorkspaceEventCallback = Callable[[], None] | Callable[[WorkspaceChangeKind, float], None]


WATCH_BUDGET_CHECK_SECONDS = 10.0

STOPPED_OBSERVER_JOIN_SECONDS = 5.0


_OBSERVER_START_FAILURES: tuple[type[BaseException], ...] = (
    ArithmeticError,
    AssertionError,
    AttributeError,
    ImportError,
    LookupError,
    OSError,
    RuntimeError,
    TypeError,
    ValueError,
    SystemExit,
    KeyboardInterrupt,
)


class WorkspaceMonitor:
    __slots__ = (
        "__weakref__",
        "_awaiting_restart",
        "_awareness_status",
        "_classifier",
        "_cross_process_owner_id",
        "_directory_counter",
        "_event_count",
        "_handler",
        "_host_budget",
        "_last_event_at",
        "_live_watch_total",
        "_now",
        "_observer",
        "_on_event",
        "_owns_shared_awareness",
        "_prior_lock_holder",
        "_probe_budget_seconds",
        "_seams",
        "_seen_files",
        "_shared_awareness_io_error",
        "_shared_consumer",
        "_shared_key",
        "_sidecar_publisher",
        "_started",
        "_workspace",
    )
    _shared_watches: ClassVar[dict[str, _SharedWorkspaceWatch]] = {}
    _observer_supervisor: ClassVar[threading.Thread | None] = None
    _supervisor_pacing: ClassVar[threading.Event] = threading.Event()
    _shared_lock: ClassVar[threading.Lock] = threading.Lock()
    _last_watch_budget_check: ClassVar[float] = 0.0

    @classmethod
    def shared_watch_snapshot(cls) -> list[tuple[str, tuple[WorkspaceMonitor, ...]]]:
        with cls._shared_lock:
            return [
                (key, tuple(sorted(shared.monitors, key=id)))
                for key, shared in sorted(cls._shared_watches.items())
            ]

    def __init__(
        self,
        workspace_path: Path,
        *,
        now: Callable[[], float] | None = None,
        on_event: WorkspaceEventCallback | None = None,
        classifier: WorkspaceChangeClassifier | None = None,
        host_budget: int | None = None,
        directory_counter: DirectoryCounter | None = None,
        live_watch_total: int | None = None,
        probe_budget_seconds: float | None = None,
        seams: WorkspaceWatchSeams | None = None,
    ) -> None:
        self._workspace = workspace_path
        self._observer: _WatchObserverProtocol | None = None
        self._shared_key: str | None = None
        self._started = False
        self._awaiting_restart = False
        self._event_count = 0
        self._seen_files: dict[str, None] = {}
        self._now: Callable[[], float] = now if now is not None else time.monotonic
        self._last_event_at: float | None = None
        if on_event is not None:
            arity = callback_arity(on_event)
            if arity not in VALID_CALLBACK_ARITIES:
                msg = (
                    f"WorkspaceMonitor on_event callback has arity {arity};"
                    f" expected 0 (legacy) or 2 (production-style forwarding of"
                    f" (kind, weight))."
                )
                raise ValueError(msg)
        self._on_event: WorkspaceEventCallback | None = on_event
        if classifier is None:
            from ralph.agents.invoke._workspace_change_classifier import (
                WorkspaceChangeClassifier,
                _normalize_workspace_change_weights,
            )

            classifier = WorkspaceChangeClassifier(
                weights=_normalize_workspace_change_weights({"source": 1.0})
            )
        self._classifier: WorkspaceChangeClassifier = classifier
        self._host_budget = host_budget
        self._directory_counter = directory_counter
        self._live_watch_total = live_watch_total
        self._probe_budget_seconds = (
            probe_budget_seconds
            if probe_budget_seconds is not None
            else CAPACITY_PROBE_BUDGET_SECONDS
        )
        self._handler: object | None = None
        self._cross_process_owner_id: str | None = None
        self._owns_shared_awareness = False
        self._shared_consumer = False
        self._prior_lock_holder: str | None = None
        self._shared_awareness_io_error: SharedAwarenessError | None = None
        self._sidecar_publisher: ThrottledSidecarPublisher | None = None
        self._awareness_status: dict[str, object] = live_fallback_status("unavailable")
        self._seams = seams if seams is not None else WorkspaceWatchSeams()

    def _watch_lock(self) -> _CrossProcessWatchLockProtocol:
        return self._seams.watch_lock or CrossProcessWatchLock

    def _create_observer(self) -> _WatchObserverProtocol | None:
        factory = self._seams.observer_factory or _create_watchdog_observer
        return factory()

    def start(self, *, resuming: bool = False) -> None:
        key = shared_workspace_key(self._workspace)
        with self._shared_lock:
            if self._started or (resuming and not self._awaiting_restart):
                return
            if self._attach_existing_watch(key):
                return
            if self._refuses_predicted_capacity() or not self._acquire_cross_process_watch_lock():
                return
            try:
                self._prepare_new_shared_watch(key)
                if self._observer is None or self._handler is None:
                    return
                observer, handler = self._observer, self._handler
                self._observer.schedule(handler, str(self._workspace), recursive=True)
                started = self._start_observer_within_budget(observer)
            except BaseException as exc:
                self._abort_start()
                if not isinstance(exc, Exception):
                    raise
                self._fall_back_after_failed_start(exc)
                return
            if not started:
                return
            self._register_new_shared_watch(key, observer, handler)
            if self._seams.supervise_in_background:
                WorkspaceMonitor._ensure_observer_supervisor()
        logger.debug("Started workspace monitoring: {}", self._workspace)

    def _refuses_predicted_capacity(self) -> bool:
        refusal = self.refusal()
        if refusal is None:
            return False
        self._activate_live_fallback(refusal.cause)
        say_refusal_once(self._workspace, refusal)
        if refusal.is_about_the_host:
            with suppress(OSError, RuntimeError, ValueError, AttributeError):
                from ralph.mcp.server._mcp_health_event import record_host_contention_signal

                record_host_contention_signal(refusal.cause)
        return True

    def _attach_existing_watch(self, key: str) -> bool:
        shared = self._shared_watches.get(key)
        if shared is not None and not shared.monitors:
            self._shared_watches.pop(key, None)
            self._stop_observer(shared.observer)
            shared = None
        if shared is None:
            return False
        shared.monitors.add(self)
        self._handler = shared.handler
        self._note_watch_joined(key)
        if observer_has_dead_thread(shared.observer):
            self._activate_live_fallback("watch_observer_restarting")
        return True

    def _note_watch_joined(self, key: str) -> None:
        self._shared_key = key
        self._started = True
        self._awareness_status = current_status()
        awareness_for_workspace(self._workspace).set_watch_active(
            events_were_missed=self._awaiting_restart
        )
        self._awaiting_restart = False

    def refusal(self) -> WatchRefusal | None:
        return refusal_to_watch(
            self._workspace,
            self._host_budget,
            self._directory_counter,
            self._live_watch_total,
            self._probe_budget_seconds,
            leaves_out=self._rule_for_dropped_directories() if can_leave_folders_out() else None,
        )

    def _rule_for_dropped_directories(self) -> Callable[[str], bool]:
        return partial(
            self._classifier.drops_tree,
            workspace_root=PurePosixPath(self._workspace.absolute().as_posix()),
        )

    def _activate_live_fallback(self, reason: str) -> None:
        self._awareness_status = live_fallback_status(reason)
        awareness_for_workspace(self._workspace).set_live_fallback(reason)

    def _prepare_new_shared_watch(self, key: str) -> None:
        observer = self._create_observer()
        if observer is None:
            self._release_cross_process_watch_lock()
            self._activate_live_fallback("observer_unavailable")
            return
        self._observer = observer
        tracker = make_change_tracker(
            self._workspace,
            partial(WorkspaceMonitor._record_event_for_key, key),
            partial(WorkspaceMonitor._record_access_for_key, key),
            ignores_directory=self._rule_for_dropped_directories(),
            rescan=partial(WorkspaceMonitor._find_lost_changes, key, self._workspace, self._seams),
            seams=self._seams,
        )
        self._handler = tracker
        bind_observer_queue(observer, tracker)
        if isinstance(observer, ObserverThatLeavesFoldersOut):
            observer.leave_out(self._rule_for_dropped_directories())

    def _start_observer_within_budget(self, observer: _WatchObserverProtocol) -> bool:
        failure: list[BaseException] = []

        def _start_observer() -> bool:
            try:
                observer.start()
            except _OBSERVER_START_FAILURES as exc:
                failure.append(exc)
            return True

        answered = call_within_budget(
            _start_observer, fallback=False, budget_seconds=self._probe_budget_seconds
        )
        if failure:
            raise failure.pop()
        if not answered:
            self._abandon_slow_watch_start()
        return answered

    def _abandon_slow_watch_start(self) -> None:
        self._observer = None
        self._handler = None
        self._release_cross_process_watch_lock()
        self._activate_live_fallback("watch_start_timed_out")

    def _abort_start(self) -> None:
        observer = self._observer
        if observer is not None:
            with suppress(BaseException):
                self._stop_observer(observer)
        self._observer = None
        self._handler = None
        self._release_cross_process_watch_lock()

    def _fall_back_after_failed_start(self, exc: Exception) -> None:
        if isinstance(exc, OSError) and exc.errno in {errno.EMFILE, errno.ENOSPC}:
            self._activate_live_fallback("watch_capacity")
            logger.warning("Workspace monitoring unavailable: inotify limit reached")
            return
        self._activate_live_fallback("observer_start_failed")
        logger.warning(
            "Workspace monitoring could not start, using live reads instead: {}: {}",
            type(exc).__name__,
            exc,
        )

    def _register_new_shared_watch(
        self, key: str, observer: _WatchObserverProtocol, handler: object
    ) -> None:
        shared = _SharedWorkspaceWatch(
            observer,
            handler,
            cross_process_owner_id=self._cross_process_owner_id,
            healthy_at=self._seams.wall_clock(),
        )
        shared.monitors.add(self)
        self._shared_watches[key] = shared
        self._note_watch_joined(key)

    def record_event(self, src_path: str) -> None:
        if is_sidecar_path(self._workspace, src_path):
            return
        kind, weight = self.classify_path(src_path)
        if weight == 0.0:
            return
        awareness_for_workspace(self._workspace).record(src_path)
        if self._owns_shared_awareness:
            self._publish_shared_awareness_change(src_path)
        self._seen_files.pop(src_path, None)
        self._seen_files[src_path] = None
        while len(self._seen_files) > _MAX_WORKSPACE_CHANGED_FILES:
            oldest = next(iter(self._seen_files))
            del self._seen_files[oldest]
        self._note_activity(kind, weight)

    def record_access(self, src_path: str) -> None:
        if is_sidecar_path(self._workspace, src_path):
            return
        kind, weight = self.classify_path(src_path)
        if weight == 0.0:
            return
        self._note_activity(kind, weight)

    def _note_activity(self, kind: WorkspaceChangeKind, weight: float) -> None:
        self._event_count += 1
        self._last_event_at = self._now()
        if self._on_event is not None:
            try:
                arity = callback_arity(self._on_event)
                if arity == TWO_ARG_ARITY:
                    two_arg = cast(
                        "Callable[[WorkspaceChangeKind, float], None]",
                        self._on_event,
                    )
                    two_arg(kind, weight)
                else:
                    zero_arg = cast("Callable[[], None]", self._on_event)
                    zero_arg()
            except (OSError, RuntimeError, ValueError, TypeError, AttributeError):
                logger.opt(exception=True).debug(
                    "workspace monitor: on_event callback raised (suppressed)"
                )

    def classify_path(self, src_path: str) -> tuple[WorkspaceChangeKind, float]:
        root = PurePosixPath(Path(self._workspace).resolve(strict=False).as_posix())
        resolved = Path(src_path).resolve(strict=False).as_posix()
        return self._classifier.classify(resolved, workspace_root=root)

    def _publish_shared_awareness_change(self, src_path: str) -> None:
        if self._shared_awareness_io_error is not None:
            self._activate_live_fallback("shared_awareness_io_failed")
            return
        try:
            relative = Path(src_path).absolute().relative_to(self._workspace.absolute())
        except ValueError:
            return
        if self._sidecar_publisher is None:
            self._sidecar_publisher = ThrottledSidecarPublisher(
                sidecar=partial(
                    self._seams.sidecar_factory or shared_awareness_for_workspace,
                    self._workspace,
                ),
                now=self._now,
                on_failure=self._activate_live_fallback,
            )
        self._sidecar_publisher.add(relative.as_posix())

    def stop(self) -> None:
        with self._shared_lock:
            was_running = self._started or self._awaiting_restart
            key = self._shared_key
            self._started = False
            self._awaiting_restart = False
            self._shared_key = None
        if not was_running:
            from ralph.mcp.explore.dirty_paths import _dirty_scheduler

            _dirty_scheduler.on_workflow_complete()
            return
        if self._sidecar_publisher is not None:
            self._sidecar_publisher.close()
            self._sidecar_publisher = None
        self._observer = None
        self._handler = None
        observer: _WatchObserverProtocol | None = None
        handler_to_close: WorkspaceChangeCoalescer | None = None
        cross_process_owner_id: str | None = None
        if key is not None:
            with self._shared_lock:
                shared = self._shared_watches.get(key)
                if shared is not None:
                    shared.monitors.discard(self)
                    if not shared.monitors:
                        self._shared_watches.pop(key, None)
                        observer = shared.observer
                        cross_process_owner_id = shared.cross_process_owner_id
                        if isinstance(shared.handler, WorkspaceChangeCoalescer):
                            handler_to_close = shared.handler
        if observer is not None:
            self._stop_observer(observer)
            if handler_to_close is not None:
                handler_to_close.close()
            release_workspace_awareness(self._workspace)
            (self._seams.sidecar_remover or remove_shared_awareness_sidecar)(self._workspace)
        if cross_process_owner_id is not None:
            self._watch_lock().release(self._workspace, cross_process_owner_id)
        if self._shared_consumer or self._owns_shared_awareness:
            from ralph.workspace._shared_awareness import release_shared_awareness

            release_shared_awareness(self._workspace)
        self._owns_shared_awareness = False
        self._shared_consumer = False
        from ralph.mcp.explore.dirty_paths import _dirty_scheduler

        _dirty_scheduler.on_workflow_complete()
        logger.debug(
            "Stopped workspace monitoring: {} ({} events)",
            self._workspace,
            self._event_count,
        )

    def _stop_observer(self, observer: _WatchObserverProtocol) -> None:
        failed: list[tuple[type[BaseException], str]] = []
        budget = self._seams.stop_observer_budget_seconds
        if budget is None:
            budget = STOP_OBSERVER_BUDGET_SECONDS

        def _stop() -> bool:
            try:
                observer.stop()
            except (
                RuntimeError,
                OSError,
                ValueError,
                TypeError,
                AttributeError,
                SystemExit,
                KeyboardInterrupt,
            ) as exc:
                failed.append((type(exc), str(exc)))
                return False
            return True

        try:
            call_within_budget(_stop, fallback=None, budget_seconds=budget)
        finally:
            observer.join(5)
        if failed:
            kind, message = failed[0]
            raise kind(message)

    def _release_cross_process_watch_lock(self) -> None:
        if self._cross_process_owner_id is None:
            return
        owner_id = self._cross_process_owner_id
        self._cross_process_owner_id = None
        workspace = self._workspace
        lock = self._watch_lock()
        call_within_budget(
            lambda: lock.release(workspace, owner_id),
            fallback=None,
            budget_seconds=self._probe_budget_seconds,
        )

    def _acquire_cross_process_watch_lock(self) -> bool:
        workspace = self._workspace
        acquired: list[str | None] = []
        lock_io_failed: list[bool] = []
        lock = self._watch_lock()

        def _try_acquire() -> bool:
            try:
                acquired.append(lock.try_acquire(workspace))
            except WatchLockIOError:
                lock_io_failed.append(True)
                return False
            return True

        answered = call_within_budget(
            _try_acquire, fallback=None, budget_seconds=self._probe_budget_seconds
        )
        if lock_io_failed:
            self._activate_live_fallback("shared_awareness_io_failed")
            return False
        if answered is None or not acquired:
            self._activate_live_fallback("watch_lock_io_timed_out")
            return False
        holder = acquired[0]
        if holder is not None:
            self._enter_shared_awareness_consumer(holder)
            return False
        self._cross_process_owner_id = lock.claimed_owner_id(self._workspace)
        if self._cross_process_owner_id is None:
            self._activate_live_fallback("cross_process_holder")
            return False
        self._prior_lock_holder = lock.last_released_holder(self._workspace)
        owner_id = self._cross_process_owner_id
        prior_holder = self._prior_lock_holder
        ownership_error: list[SharedAwarenessError] = []
        sidecar_factory = self._seams.sidecar_factory or shared_awareness_for_workspace

        def _begin_ownership() -> bool:
            try:
                sidecar_factory(workspace).begin_ownership(owner_id, prior_holder=prior_holder)
            except SharedAwarenessError as exc:
                ownership_error.append(exc)
            return True

        answered_ownership = call_within_budget(
            _begin_ownership, fallback=None, budget_seconds=self._probe_budget_seconds
        )
        if ownership_error:
            self._shared_awareness_io_error = ownership_error[0]
        if answered_ownership is None:
            self._activate_live_fallback("watch_lock_io_timed_out")
            return False
        self._owns_shared_awareness = True
        return True

    def _enter_shared_awareness_consumer(self, holder: str) -> None:
        sidecar = (self._seams.sidecar_factory or shared_awareness_for_workspace)(self._workspace)
        polled: list[SharedAwarenessState] = []
        poll_failed: list[bool] = []

        def _poll() -> bool:
            try:
                polled.append(sidecar.poll())
            except SharedAwarenessError:
                poll_failed.append(True)
                return False
            return True

        answered = call_within_budget(
            _poll, fallback=None, budget_seconds=self._probe_budget_seconds
        )
        if poll_failed:
            self._activate_live_fallback("shared_awareness_io_failed")
            return
        if answered is None or not polled:
            self._activate_live_fallback("watch_lock_io_timed_out")
            return
        state = polled[0]
        self._shared_consumer = True
        self._started = True
        awareness = awareness_for_workspace(self._workspace)
        paths = list(state.paths)
        if paths or state.overflowed:
            for path in paths:
                awareness.record_relative(path)
        epoch = state.epoch
        call_within_budget(
            lambda: sidecar.claim_epoch(epoch),
            fallback=None,
            budget_seconds=self._probe_budget_seconds,
        )
        self._awareness_status = {
            "mode": "shared_awareness",
            "freshness": awareness.snapshot()["freshness"],
            "cause": "cross_process_holder",
            "shared_owner": holder,
            "shared_epoch": state.epoch,
            "automatic_recovery": True,
            "safe_next_action": (
                "Consuming the owning process's shared awareness; no duplicate "
                "observer is registered."
            ),
        }

    @classmethod
    def _ensure_observer_supervisor(cls) -> None:
        if cls._observer_supervisor is not None and cls._observer_supervisor.is_alive():
            return
        supervisor = threading.Thread(
            target=cls._supervise_observers,
            name="ralph-workspace-watch-supervisor",
            daemon=True,
        )
        cls._observer_supervisor = supervisor
        supervisor.start()

    @classmethod
    def _supervise_observers(cls) -> None:
        while True:
            cls._supervisor_pacing.wait(OBSERVER_HEALTH_INTERVAL_SECONDS)
            with cls._shared_lock:
                if not cls._shared_watches:
                    cls._observer_supervisor = None
                    return
            cls.supervise_observers_once(in_background=True)

    @classmethod
    def supervise_observers_once(cls, *, in_background: bool = False) -> int:
        crashed: list[tuple[str, _SharedWorkspaceWatch]] = []
        with cls._shared_lock:
            for key, shared in cls._shared_watches.items():
                seams = next((monitor._seams for monitor in shared.monitors), None)
                if seams is None or (in_background and not seams.supervise_in_background):
                    continue
                checked_at = seams.wall_clock()
                if not observer_has_dead_thread(shared.observer):
                    shared.healthy_at = checked_at
                elif shared.restarts <= MAX_OBSERVER_RESTARTS:
                    crashed.append((key, shared))
        for key, shared in crashed:
            cls._restart_crashed_watch(key, shared)
        cls._enforce_watch_budget()
        return len(crashed)

    @classmethod
    def _enforce_watch_budget(cls) -> int:
        with cls._shared_lock:
            watches = list(cls._shared_watches.items())
        if not watches:
            return 0
        probe = next(
            (
                monitor._seams.watch_count_probe
                for _key, shared in watches
                for monitor in tuple(shared.monitors)
                if monitor._seams.watch_count_probe is not None
            ),
            None,
        )
        if probe is None:
            now = time.monotonic()
            if now - cls._last_watch_budget_check < WATCH_BUDGET_CHECK_SECONDS:
                return 0
            cls._last_watch_budget_check = now
            probe = process_inotify_watch_count
        count = probe()
        if count is None or count <= PROCESS_WATCH_BUDGET:
            return 0
        logger.warning(
            "Workspace watchers hold {} inotify watches (budget {}); stopping them and using "
            "live reads for the rest of the run",
            count,
            PROCESS_WATCH_BUDGET,
        )
        for key, shared in watches:
            with cls._shared_lock:
                if cls._shared_watches.get(key) is not shared:
                    continue
                cls._shared_watches.pop(key, None)
            with suppress(OSError, RuntimeError, ValueError, TypeError, AttributeError):
                shared.observer.stop()
                shared.observer.join(STOPPED_OBSERVER_JOIN_SECONDS)
            monitors = tuple(shared.monitors)
            if monitors:
                monitors[0]._release_cross_process_watch_lock()
            for monitor in monitors:
                monitor._started = False
                monitor._shared_key = None
                monitor._observer = None
                monitor._handler = None
                monitor._activate_live_fallback("watch_budget_exceeded")
        return len(watches)

    @classmethod
    def _restart_crashed_watch(cls, key: str, shared: _SharedWorkspaceWatch) -> None:
        with cls._shared_lock:
            monitors = tuple(shared.monitors)
        if not monitors:
            return
        workspace, seams = monitors[0]._workspace, monitors[0]._seams
        if shared.restarts >= MAX_OBSERVER_RESTARTS:
            logger.warning(
                "Workspace watcher for {} died again after {} restarts; falling back to live "
                "reads for the rest of the run",
                workspace,
                shared.restarts,
            )
            shared.restarts += 1
            for monitor in monitors:
                monitor._activate_live_fallback("watch_observer_died")
            return
        for monitor in monitors:
            monitor._activate_live_fallback("watch_observer_restarting")
        delay = observer_restart_delay_seconds(shared.restarts)
        if seams.observer_restart_sleep is not None:
            seams.observer_restart_sleep(delay)
        else:
            cls._supervisor_pacing.wait(delay)
        waiting = cls._detach_crashed_watch(key, shared)
        if waiting is None:
            return
        with suppress(OSError, RuntimeError, ValueError, TypeError, AttributeError):
            shared.observer.stop()
            shared.observer.join(STOPPED_OBSERVER_JOIN_SECONDS)
        waiting[0]._release_cross_process_watch_lock()
        replacement = cls._resume_monitors(key, waiting)
        if replacement is None:
            cls._give_up_restart(workspace, seams, waiting)
            return
        replacement.restarts = shared.restarts + 1
        cls._record_missed_changes(key, workspace, seams, shared.healthy_at)
        logger.warning(
            "Workspace watcher thread for {} died; restarted the observer ({}/{})",
            workspace,
            replacement.restarts,
            MAX_OBSERVER_RESTARTS,
        )

    @classmethod
    def _detach_crashed_watch(
        cls, key: str, shared: _SharedWorkspaceWatch
    ) -> tuple[WorkspaceMonitor, ...] | None:
        with cls._shared_lock:
            if cls._shared_watches.get(key) is not shared:
                return None
            cls._shared_watches.pop(key, None)
            monitors: list[WorkspaceMonitor] = []
            for monitor in shared.monitors:
                monitors.insert(
                    len(monitors) if monitor._cross_process_owner_id is None else 0, monitor
                )
                monitor._started = False
                monitor._awaiting_restart = True
                monitor._shared_key = None
                monitor._observer = None
                monitor._handler = None
                monitor._cross_process_owner_id = None
            if monitors:
                monitors[0]._cross_process_owner_id = shared.cross_process_owner_id
        return tuple(monitors)

    @classmethod
    def _resume_monitors(
        cls, key: str, waiting: tuple[WorkspaceMonitor, ...]
    ) -> _SharedWorkspaceWatch | None:
        replacement: _SharedWorkspaceWatch | None = None
        for monitor in waiting:
            monitor.start(resuming=True)
            with cls._shared_lock:
                replacement = cls._shared_watches.get(key)
                if replacement is None and monitor._awaiting_restart:
                    return None
        return replacement

    @classmethod
    def _give_up_restart(
        cls, workspace: Path, seams: WorkspaceWatchSeams, waiting: tuple[WorkspaceMonitor, ...]
    ) -> None:
        with cls._shared_lock:
            stranded = [monitor for monitor in waiting if monitor._awaiting_restart]
            for monitor in stranded:
                monitor._awaiting_restart = False
        for monitor in stranded:
            monitor._activate_live_fallback("watch_observer_restart_failed")
        if stranded:
            logger.warning("Workspace watcher restart failed for {}", workspace)
            return
        release_workspace_awareness(workspace)
        (seams.sidecar_remover or remove_shared_awareness_sidecar)(workspace)

    @classmethod
    def _find_lost_changes(
        cls, key: str, workspace: Path, seams: WorkspaceWatchSeams, since: float
    ) -> bool:
        found = cls._record_changes_since(key, workspace, seams, since)
        if found is None:
            return False
        logger.debug("Found {} changed files in {}", len(found.paths), workspace)
        return found.complete

    @classmethod
    def _record_changes_since(
        cls, key: str, workspace: Path, seams: WorkspaceWatchSeams, since: float
    ) -> MissedWorkspaceChanges | None:
        monitors = cls._monitors_for_key(key)
        if not monitors:
            return None
        classifier = monitors[0]._classifier
        root = PurePosixPath(workspace.absolute().as_posix())
        missed = find_missed_changes(
            workspace.absolute(),
            since,
            ignores_tree=lambda directory: classifier.ignores_tree(directory, workspace_root=root),
            counts=lambda path: classifier.classify(path, workspace_root=root)[1] > 0.0,
            changed_at=seams.changed_at,
            now=seams.scan_clock,
        )
        still_watching = cls._monitors_for_key(key)
        for monitor in monitors:
            if monitor in still_watching:
                for path in missed.paths:
                    monitor.record_event(path)
        return missed

    @classmethod
    def _record_missed_changes(
        cls, key: str, workspace: Path, seams: WorkspaceWatchSeams, since: float
    ) -> None:
        missed = cls._record_changes_since(key, workspace, seams, since)
        if missed is None:
            return
        if missed.complete:
            logger.info(
                "Workspace watcher for {} recovered {} changes made while it was down",
                workspace,
                len(missed.paths),
            )
            return
        awareness_for_workspace(workspace).note_unseen_changes("missed_changes_scan_incomplete")
        logger.warning(
            "Workspace watcher for {} recovered {} changes made while it was down, but the scan "
            "reached its limit; the index stays stale until its next refresh",
            workspace,
            len(missed.paths),
        )

    @classmethod
    def _record_event_for_key(cls, key: str, src_path: str) -> None:
        for monitor in cls._monitors_for_key(key):
            monitor.record_event(src_path)

    @classmethod
    def _record_access_for_key(cls, key: str, src_path: str) -> None:
        for monitor in cls._monitors_for_key(key):
            monitor.record_access(src_path)

    @classmethod
    def _monitors_for_key(cls, key: str) -> tuple[WorkspaceMonitor, ...]:
        with cls._shared_lock:
            shared = cls._shared_watches.get(key)
            return tuple(shared.monitors) if shared is not None else ()

    def dispatch_event(self, event: object) -> None:
        if self._handler is None:
            return
        handler = cast("_HandlerWithDispatch", self._handler)
        handler.dispatch(event)
        if isinstance(handler, WorkspaceChangeCoalescer):
            handler.flush()

    @property
    def awareness_status(self) -> dict[str, object]:
        shared = self._shared_watches.get(self._shared_key) if self._shared_key else None
        if shared is not None and observer_has_dead_thread(shared.observer):
            return live_fallback_status("watch_observer_died")
        unseen_cause = awareness_for_workspace(self._workspace).unseen_changes_cause
        if shared is not None and unseen_cause is not None:
            return unseen_changes_status(unseen_cause)
        return dict(self._awareness_status)

    @property
    def event_count(self) -> int:
        return self._event_count

    @property
    def last_event_at(self) -> float | None:
        return self._last_event_at

    def reset_last_event_at(self) -> None:
        self._last_event_at = None
        self._event_count = 0
        self._seen_files.clear()

    def set_on_event(self, on_event: WorkspaceEventCallback | None) -> None:
        if on_event is not None:
            arity = callback_arity(on_event)
            if arity not in VALID_CALLBACK_ARITIES:
                msg = (
                    f"WorkspaceMonitor on_event callback has arity {arity};"
                    f" expected 0 (legacy) or 2 (production-style forwarding of"
                    f" (kind, weight))."
                )
                raise ValueError(msg)
        self._on_event = on_event

    @property
    def changed_files(self) -> set[str]:
        return set(self._seen_files)
