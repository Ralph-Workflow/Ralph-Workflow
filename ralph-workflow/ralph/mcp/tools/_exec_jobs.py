from __future__ import annotations

import collections
import contextlib
import dataclasses
import io
import logging
import secrets
import subprocess
import threading
import time
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import IO, TYPE_CHECKING, Literal

import ralph.timeout_defaults as td
from ralph.agents.invoke.agent_temp_dir import create_private_tmpdir, remove_private_tmpdir
from ralph.mcp.tools._exec_child_env import exec_child_env
from ralph.mcp.tools._exec_directory import directory_label
from ralph.mcp.tools._exec_job_limit import (
    extend_limit,
    is_past_limit,
    limit_warning,
    note_own_work,
    remaining_s,
    work_at_limit,
)
from ralph.mcp.tools._exec_job_output import (
    drain_readers,
    format_job_output,
    lost_job_output,
    serialize_liveness_verdict,
)
from ralph.mcp.tools._exec_job_psutil_module import DEFAULT_PSUTIL_MODULE
from ralph.mcp.tools._exec_job_runtime_hooks import register_session_end_hook
from ralph.mcp.tools._exec_job_stop import (
    chargeable_idle_s,
    idle_stop_cause,
    idle_unpolled_s,
    kill_issuer_for_cause,
    processes_left_behind,
    stop_escaped_groups,
    was_sampled_recently,
)
from ralph.mcp.tools._exec_job_text import command_label, extra_slot_text, unpolled_limit_text
from ralph.mcp.tools._exec_output_spill import open_output_file
from ralph.mcp.tools._exec_quick_reads import quick_read_obstacle, without_git_helpers
from ralph.mcp.tools.client_tool_names import name_tools_for_connected_client
from ralph.mcp.tools.exec_stream_capture import StreamCapture
from ralph.process.manager import (
    ProcessManager,
    SpawnOptions,
    get_process_manager,
)
from ralph.process.manager._liveness_assessor import (
    LivenessConfig,
    LivenessVerdict,
    StallIntegrator,
    SuspicionClock,
    assess,
    default_liveness_config,
)
from ralph.process.manager._liveness_sampler import (
    OutputEvidence,
    TreeSampler,
    _PsutilModuleLike,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from ralph.process.manager._managed_process import ManagedProcess

logger = logging.getLogger(__name__)

KillCause = Literal[
    "stalled", "no_progress", "hard_cap", "abandoned", "quick_slot", "session_end", "restart_lost"
]
_MAX_UNTERMINATED_LINE_BYTES = 1000
_READER_DRAIN_TIMEOUT_S = 1.0
_READER_DRAIN_ROUNDS = 5
_SLOT_POLL_S = 0.05
_ENDING_JOB_WAIT_S = _READER_DRAIN_ROUNDS * _READER_DRAIN_TIMEOUT_S + 2.0


@dataclass
class _JobSnapshot:
    job_id: str
    running: bool
    elapsed_s: float
    output: dict[str, object]
    verdict: LivenessVerdict | None
    instruction: str
    unpolled_limit: str = ""
    remaining_s: int | None = None
    limit_warning: str | None = None
    directory: str | None = None


@dataclass
class _JobResult:
    job_id: str
    returncode: int | None
    output: dict[str, object]
    kill_cause: KillCause | None
    verdict: LivenessVerdict | None
    elapsed_s: float
    cancelled: bool = False
    ceiling_ms: int | None = None
    redelivered: bool = False
    stopped_background_processes: int = 0
    work_at_limit: str = ""
    directory: str | None = None


@dataclass
class _ProgressSubscription:
    request_id: str
    progress_token: str
    sink: Callable[[dict[str, object]], None]
    job_id: str | None = None


class _ExecJobError(Exception):
    __slots__ = ("job_id", "reason")

    def __init__(self, job_id: str, reason: str) -> None:
        self.job_id = job_id
        self.reason = reason
        super().__init__(f"Job {job_id}: {reason}" if job_id else reason)


JobSnapshot = _JobSnapshot
JobResult = _JobResult
ProgressSubscription = _ProgressSubscription
ExecJobError = _ExecJobError


class _ActiveJob:
    __slots__ = (
        "cancelled",
        "capability",
        "ceiling_ms",
        "clock",
        "command",
        "directory",
        "done_event",
        "handle",
        "idle_unpolled_s",
        "job_id",
        "kill_cause",
        "last_output_at",
        "last_own_work_at",
        "last_sample_time",
        "last_wait_time",
        "latest_verdict",
        "liveness_config",
        "lock",
        "max_runtime_ms",
        "output_lines",
        "psutil_module",
        "quick",
        "reader_threads",
        "returncode",
        "runner_thread",
        "running",
        "spill_dir",
        "stall_integrator",
        "start_time",
        "stderr",
        "stdout",
        "stopped_background_processes",
        "suspicion_clock",
        "suspicious_started_at",
        "timeout_ms",
        "tmpdir",
        "tree_sampler",
        "uncharged_slot_wait_s",
        "watcher_thread",
    )

    def __init__(
        self,
        job_id: str,
        command: Sequence[str],
        capability: str,
        directory: str | None,
        timeout_ms: int,
        max_runtime_ms: int | None,
        clock: Callable[[], float],
        liveness_config: LivenessConfig,
        psutil_module: _PsutilModuleLike,
        spill_dir: Path | None = None,
    ) -> None:
        self.job_id = job_id
        self.tmpdir: Path | None = None
        self.command = tuple(command)
        self.capability = capability
        self.directory = directory
        self.timeout_ms = timeout_ms
        self.max_runtime_ms = max_runtime_ms
        self.clock = clock
        self.liveness_config = liveness_config
        self.psutil_module = psutil_module
        self.spill_dir = spill_dir

        self.quick = False
        self.start_time = clock()
        self.uncharged_slot_wait_s = 0.0
        self.last_wait_time = self.start_time
        self.idle_unpolled_s = 0.0
        self.last_sample_time = self.start_time
        if max_runtime_ms is not None:
            ceiling_s = min(max_runtime_ms / 1000.0, td.EXEC_JOB_CEILING_MAX_S)
        else:
            ceiling_s = td.EXEC_JOB_CEILING_S
        self.ceiling_ms = int(ceiling_s * 1000)
        self.last_output_at: float | None = None
        self.last_own_work_at: float | None = None
        self.suspicious_started_at: float | None = None

        self.lock = threading.Lock()
        self.done_event = threading.Event()

        self.handle: ManagedProcess | None = None
        self.running = True
        self.cancelled = False
        self.kill_cause: KillCause | None = None
        self.returncode: int | None = None
        self.stopped_background_processes = 0
        self.latest_verdict: LivenessVerdict | None = LivenessVerdict(
            score=0.0,
            pressure=0.0,
            stall_window_s=timeout_ms / 1000.0,
            strongest_rule="",
            suspicious=False,
            verdict_kind="working",
            signals={},
            elapsed_s=0.0,
        )
        self.suspicion_clock = SuspicionClock(threshold_s=td.EXEC_SUSPICIOUS_REPORT_S)

        self.stdout = StreamCapture()
        self.stderr = StreamCapture()

        self.output_lines: collections.deque[OutputEvidence] = collections.deque(maxlen=1000)
        self.stall_integrator = StallIntegrator(theta=liveness_config.stall_theta)
        self.tree_sampler = TreeSampler(psutil_module, clock, liveness_config)
        self.runner_thread: threading.Thread | None = None
        self.watcher_thread: threading.Thread | None = None
        self.reader_threads: tuple[threading.Thread, ...] = ()


class ExecJobRegistry:
    __slots__ = (
        "_background_sampler",
        "_clock",
        "_delivered_job_ids",
        "_ending_job_wait_s",
        "_finished_capabilities",
        "_finished_results",
        "_liveness_config",
        "_lock",
        "_pm",
        "_psutil_module",
        "_reader_drain_timeout_s",
        "_reclaim_lock",
        "_running_jobs",
        "_sample_interval_s",
        "_shutdowns",
        "_slot_pause",
        "_spill_dir",
        "_subscriptions",
    )

    def __init__(
        self,
        *,
        process_manager: ProcessManager | None = None,
        clock: Callable[[], float] | None = None,
        liveness_config: LivenessConfig | None = None,
        psutil_module: _PsutilModuleLike | None = None,
        sample_interval_s: float = td.EXEC_LIVENESS_SAMPLE_INTERVAL_S,
        auto_register_runtime_hooks: bool = True,
        background_sampler: bool = True,
        spill_dir: Path | None = None,
        reader_drain_timeout_s: float = _READER_DRAIN_TIMEOUT_S,
        ending_job_wait_s: float = _ENDING_JOB_WAIT_S,
        slot_pause: Callable[[float], object] | None = None,
    ) -> None:
        self._pm = process_manager if process_manager is not None else get_process_manager()
        self._clock = clock if clock is not None else time.monotonic
        self._liveness_config = (
            liveness_config if liveness_config is not None else default_liveness_config()
        )
        self._psutil_module: _PsutilModuleLike = (
            psutil_module if psutil_module is not None else DEFAULT_PSUTIL_MODULE
        )
        self._sample_interval_s = sample_interval_s
        self._background_sampler = background_sampler
        self._spill_dir = spill_dir
        self._reader_drain_timeout_s = reader_drain_timeout_s
        self._ending_job_wait_s = ending_job_wait_s
        self._slot_pause = slot_pause if slot_pause is not None else time.sleep
        self._shutdowns = 0

        self._lock = threading.Lock()
        self._reclaim_lock = threading.Lock()
        self._running_jobs: dict[str, _ActiveJob] = {}
        self._finished_results: collections.deque[JobResult] = collections.deque(
            maxlen=td.EXEC_JOB_RESULT_FIFO
        )
        self._finished_capabilities: dict[str, str] = {}
        self._delivered_job_ids: set[str] = set()
        self._subscriptions: dict[str, ProgressSubscription] = {}

        if auto_register_runtime_hooks:
            register_session_end_hook(lambda: self.shutdown_all("session_end"))

    def is_running(self, job_id: str) -> bool:
        with self._lock:
            return job_id in self._running_jobs

    def note_output(self, job_id: str, *, capability: str) -> None:
        with self._lock:
            job = self._lookup_job_locked(job_id, capability)
            if not isinstance(job, JobResult):
                job.last_output_at = self._clock()

    def last_finished_result(self) -> JobResult | None:
        with self._lock:
            return self._finished_results[-1] if self._finished_results else None

    def subscribe_progress(self, sub: ProgressSubscription) -> None:
        with self._lock:
            self._subscriptions[sub.request_id] = sub

    def unsubscribe_progress(self, request_id: str) -> None:
        with self._lock:
            self._subscriptions.pop(request_id, None)

    def _render_job_output(self, job: _ActiveJob) -> dict[str, object]:
        with job.lock:
            self._save_long_output(job)
            return format_job_output(job.stdout, job.stderr)

    def _save_long_output(self, job: _ActiveJob) -> None:
        streams = (job.stdout, job.stderr)
        if not any(stream.is_long for stream in streams):
            return
        for stream in streams:
            if not stream.fits_preview:
                stream.ensure_file(partial(open_output_file, job.spill_dir))
            stream.flush()

    def _finish_output(self, job: _ActiveJob) -> None:
        open_streams = [reader.is_alive() for reader in job.reader_threads] or [False, False]
        if any(open_streams):
            logger.warning("Exec job %s: output is still open; it may be partial", job.job_id)
        with job.lock:
            self._save_long_output(job)
            for stream, still_open in zip((job.stdout, job.stderr), open_streams, strict=True):
                stream.finish(still_open=still_open)

    def _dispatch_progress_for_job(self, job: _ActiveJob) -> None:
        with self._lock:
            matching_subs = [
                sub for sub in self._subscriptions.values() if sub.job_id == job.job_id
            ]

        if not matching_subs:
            return

        now = self._clock()
        verdict = job.latest_verdict
        payload = {
            "job_id": job.job_id,
            "elapsed_s": max(0.0, now - job.start_time),
            "verdict": verdict,
            "verdict_kind": verdict.verdict_kind if verdict else "unknown",
            "score": verdict.score if verdict else 0.0,
            "pressure": verdict.pressure if verdict else 0.0,
        }

        for sub in matching_subs:
            sub_payload = dict(payload)
            sub_payload["progressToken"] = sub.progress_token
            try:
                sub.sink(sub_payload)
            except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
                self.unsubscribe_progress(sub.request_id)

    def _teardown_progress_for_job(self, job_id: str) -> None:
        with self._lock:
            to_remove = [
                req_id for req_id, sub in self._subscriptions.items() if sub.job_id == job_id
            ]
            for req_id in to_remove:
                self._subscriptions.pop(req_id, None)

    def _stop_leftovers(self, job: _ActiveJob) -> None:
        if job.handle is not None:
            with contextlib.suppress(Exception):
                self._pm.cleanup_orphans(job.handle)
                stop_escaped_groups(self._pm, job.handle)

    def _settle_job(self, job: _ActiveJob, returncode: int | None, cause: KillCause | None) -> None:
        self._stop_leftovers(job)
        drain_readers(
            job.reader_threads,
            (job.stdout, job.stderr),
            round_s=self._reader_drain_timeout_s,
            rounds=_READER_DRAIN_ROUNDS,
        )
        self._finish_job(job, returncode, cause)

    def _finish_job(self, job: _ActiveJob, returncode: int | None, cause: KillCause | None) -> None:
        try:
            self._finish_output(job)
            result = self._build_job_result(
                job, returncode=returncode, kill_cause=cause, cancelled=job.cancelled
            )
        except Exception as error:
            logger.exception("Exec job %s: its output could not be collected", job.job_id)
            result = JobResult(
                job_id=job.job_id,
                returncode=returncode,
                output=lost_job_output(error),
                kill_cause=cause,
                verdict=job.latest_verdict,
                elapsed_s=max(0.0, job.last_sample_time - job.start_time),
                cancelled=job.cancelled,
                ceiling_ms=job.ceiling_ms,
                directory=job.directory,
            )
        self._publish_finished_result(job, result)
        job.done_event.set()

    def _build_job_result(
        self,
        job: _ActiveJob,
        *,
        returncode: int | None,
        kill_cause: KillCause | None,
        cancelled: bool,
    ) -> JobResult:
        now = self._clock()
        return JobResult(
            job_id=job.job_id,
            returncode=returncode,
            output=self._render_job_output(job),
            kill_cause=kill_cause,
            verdict=job.latest_verdict,
            elapsed_s=max(0.0, now - job.start_time),
            cancelled=cancelled,
            ceiling_ms=job.ceiling_ms,
            stopped_background_processes=job.stopped_background_processes,
            work_at_limit=work_at_limit(job) if kill_cause == "hard_cap" else "",
            directory=job.directory,
        )

    def _publish_finished_result(self, job: _ActiveJob, result: JobResult) -> None:
        if job.tmpdir is not None:
            with contextlib.suppress(OSError):
                remove_private_tmpdir(job.tmpdir)
            job.tmpdir = None
        with self._lock:
            self._running_jobs.pop(job.job_id, None)
            self._finished_results.append(result)
            self._finished_capabilities[job.job_id] = job.capability
            valid_ids = {r.job_id for r in self._finished_results}
            self._finished_capabilities = {
                k: v for k, v in self._finished_capabilities.items() if k in valid_ids
            }
            self._delivered_job_ids &= valid_ids
        self._teardown_progress_for_job(job.job_id)

    def _kill_job(
        self,
        job: _ActiveJob,
        cause: KillCause | None,
        *,
        unless_polled_since: float | None = None,
    ) -> None:
        if self._stop_command(job, cause, unless_polled_since):
            self._settle_job(job, job.returncode, cause)

    def _stop_command(
        self, job: _ActiveJob, cause: KillCause | None, unless_polled_since: float | None = None
    ) -> bool:
        with self._lock:
            if not job.running:
                return False
            if unless_polled_since is not None and job.last_wait_time > unless_polled_since:
                return False
            if cause == "hard_cap" and not is_past_limit(job, self._clock()):
                return False
            job.running = False
            job.kill_cause = cause

        if job.handle is not None:
            with contextlib.suppress(Exception):
                self._pm.terminate(
                    job.handle,
                    grace_period_s=0.0,
                    issuer=kill_issuer_for_cause(cause),
                )
        return True

    def _stop_unless_polled(self, job: _ActiveJob, cause: KillCause, polled_at: float) -> None:
        logger.info("Exec job %s is stopped as %s unless it is polled now", job.job_id, cause)
        self._kill_job(job, cause=cause, unless_polled_since=polled_at)

    def _mark_finished(self, job: _ActiveJob, returncode: int) -> None:
        with self._lock:
            if not job.running:
                return
            job.running = False
            job.returncode = returncode
            job.kill_cause = None

        job.stopped_background_processes = processes_left_behind(self._pm, job.handle)
        self._settle_job(job, returncode, None)

    def step_job(self, job_id: str, dt: float | None = None) -> None:
        with self._lock:
            job = self._running_jobs.get(job_id)
        if job is None or not job.running:
            return

        now = self._clock()
        step_dt = max(0.0, now - job.last_sample_time) if dt is None else dt
        polled_at = job.last_wait_time
        observed_unpolled_s = (
            now - max(job.last_sample_time, polled_at) if was_sampled_recently(job, now) else 0.0
        )
        job.last_sample_time = now

        if job.handle is not None:
            rc = job.handle.poll()
            if rc is not None:
                self._mark_finished(job, returncode=rc)
                return

        if is_past_limit(job, now):
            logger.info("Exec job %s is stopped at its limit unless it is extended now", job.job_id)
            self._kill_job(job, cause="hard_cap")
            return

        if (
            job.quick
            and now - job.start_time >= td.EXEC_QUICK_JOB_MAX_S
            and not self._take_normal_slot(job)
        ):
            self._kill_job(job, cause="quick_slot")
            return

        pid = job.handle.pid if job.handle is not None else 0
        with job.lock:
            samples = list(job.output_lines)
            last_out = job.last_output_at

        window = job.tree_sampler.sample(pid, last_out, samples)
        note_own_work(job, window, now)
        raw_verdict = assess(window, job.liveness_config)

        stall_window_s = job.timeout_ms / 1000.0
        observed_dt = step_dt if window.measures_activity else 0.0
        looks_stuck = raw_verdict.score < job.liveness_config.stall_theta
        idle_limit_s = chargeable_idle_s(job, now)
        new_pressure = job.stall_integrator.step(
            raw_verdict.score, observed_dt, limit_s=idle_limit_s
        )

        job.suspicion_clock.step(
            strongest_rule=raw_verdict.strongest_rule, dt=observed_dt, limit_s=idle_limit_s
        )

        verdict = dataclasses.replace(
            raw_verdict,
            pressure=new_pressure,
            stall_window_s=stall_window_s,
        )
        job.latest_verdict = verdict

        logger.info(
            "Exec job %s sample: score=%.2f pressure=%.2f/%.1f rule=%s kind=%s signals=%s",
            job.job_id,
            verdict.score,
            verdict.pressure,
            verdict.stall_window_s,
            verdict.strongest_rule,
            verdict.verdict_kind,
            verdict.signals,
        )

        with self._lock:
            if not looks_stuck or job.last_wait_time > polled_at:
                job.idle_unpolled_s = 0.0
            else:
                job.idle_unpolled_s += max(0.0, observed_unpolled_s)
        idle_cause = idle_stop_cause(job, now)
        if idle_cause is not None:
            self._stop_unless_polled(job, idle_cause, polled_at)
            return

        self._dispatch_progress_for_job(job)

    def _read_stream(
        self, job: _ActiveJob, stream: IO[bytes] | None, is_stdout: bool = True
    ) -> None:
        if stream is None:
            return
        buffer_line = bytearray()
        try:
            while True:
                try:
                    chunk = (
                        stream.read1(8192)
                        if isinstance(stream, io.BufferedIOBase)
                        else stream.read(8192)
                    )
                except (OSError, ValueError, TypeError):
                    break
                if not chunk:
                    break
                now = self._clock()
                with job.lock:
                    job.last_output_at = now
                    capture = job.stdout if is_stdout else job.stderr
                    capture.append(chunk, partial(open_output_file, job.spill_dir))

                    buffer_line.extend(chunk)
                    while b"\n" in buffer_line:
                        line_bytes, _, rest = buffer_line.partition(b"\n")
                        buffer_line = bytearray(rest)
                        decoded = line_bytes.decode("utf-8", errors="replace").strip()
                        if decoded:
                            job.output_lines.append(OutputEvidence(now, decoded))
                    if len(buffer_line) > _MAX_UNTERMINATED_LINE_BYTES:
                        decoded = buffer_line.decode("utf-8", errors="replace").strip()
                        job.output_lines.append(OutputEvidence(now, decoded))
                        buffer_line = bytearray()
        finally:
            with contextlib.suppress(Exception):
                stream.close()

    def _watch_job(self, job: _ActiveJob, handle: ManagedProcess) -> None:
        while job.running and not job.done_event.is_set():
            try:
                rc = handle.poll()
            except (OSError, RuntimeError, ValueError, TypeError, AttributeError):
                rc = None
            if rc is not None:
                self._mark_finished(job, returncode=rc)
                break
            if job.done_event.wait(timeout=0.02):
                break

    def _runner_loop(self, job: _ActiveJob) -> None:
        while not job.done_event.wait(timeout=self._sample_interval_s):
            if job.done_event.is_set():
                break
            self.step_job(job.job_id)

    @staticmethod
    def _spawn_daemon(target: Callable[[], None], name: str) -> threading.Thread:
        thread = threading.Thread(target=target, name=name, daemon=True)
        thread.start()
        return thread

    def _has_normal_slot_locked(self) -> bool:
        taken = sum(not job.quick for job in self._running_jobs.values())
        return taken < td.EXEC_MAX_RUNNING_JOBS

    def _has_quick_slot_locked(self) -> bool:
        taken = sum(job.quick for job in self._running_jobs.values())
        return taken < td.EXEC_MAX_QUICK_JOBS

    def _take_normal_slot(self, job: _ActiveJob) -> bool:
        with self._lock:
            if self._has_normal_slot_locked():
                job.quick = False
        return not job.quick

    def _slot_refusal_locked(self, obstacle: str | None) -> str:
        now = self._clock()
        jobs = "\n".join(
            f"- {job.job_id} (running {max(0.0, now - job.start_time):.0f}s): "
            f"{command_label(job.command, job.directory)}"
            for job in self._running_jobs.values()
        )
        return (
            f"Running job limit exceeded (max {td.EXEC_MAX_RUNNING_JOBS}). Running jobs:\n{jobs}\n"
            + name_tools_for_connected_client(
                "Call exec_wait with a job_id until that job finishes, or exec_cancel to stop one "
                "you no longer need, then retry this command. read_file, grep_files, git_show and "
                "git_log need no job slot."
            )
            + "\n"
            + extra_slot_text(obstacle)
        )

    def _claim_slot(
        self, create: Callable[[], _ActiveJob], slot_wait_ms: int, *, obstacle: str | None
    ) -> _ActiveJob:
        requested_at = self._clock()
        shutdowns_before = self._shutdowns
        while True:
            with self._lock:
                if self._shutdowns != shutdowns_before:
                    raise ExecJobError("", "the exec job registry has shut down")
                waited_s = self._clock() - requested_at
                normal = self._has_normal_slot_locked()
                if normal or (obstacle is None and self._has_quick_slot_locked()):
                    active = create()
                    active.quick = not normal
                    active.uncharged_slot_wait_s = waited_s
                    self._running_jobs[active.job_id] = active
                    return active
                remaining_s = slot_wait_ms / 1000.0 - waited_s
                refusal = self._slot_refusal_locked(obstacle)
            if remaining_s > 0:
                self._slot_pause(min(remaining_s, _SLOT_POLL_S))
            elif not self._free_slot_held_by_idle_job():
                raise ExecJobError("", refusal)

    def _free_slot_held_by_idle_job(self) -> bool:
        with self._reclaim_lock:
            with self._lock:
                if self._has_normal_slot_locked():
                    return True
                now = self._clock()
                jobs = list(self._running_jobs.values())
                ending = next((job for job in jobs if not job.running), None)
                idle = [
                    job
                    for job in jobs
                    if was_sampled_recently(job, now)
                    and job.idle_unpolled_s >= td.EXEC_JOB_ABANDON_S
                ]
                longest_idle = max(idle, key=idle_unpolled_s, default=None)
                polled_at = longest_idle.last_wait_time if longest_idle is not None else 0.0
            if ending is not None:
                return ending.done_event.wait(timeout=self._ending_job_wait_s)
            if longest_idle is None:
                return False
            self._stop_unless_polled(longest_idle, "abandoned", polled_at)
            return True

    def start(
        self,
        command: Sequence[str],
        *,
        cwd: str | None = None,
        workspace_root: str | None = None,
        timeout_ms: int = td.EXEC_DEFAULT_TIMEOUT_MS,
        max_runtime_ms: int | None = None,
        capability: str,
        progress: ProgressSubscription | None = None,
        slot_wait_ms: int = 0,
        spill_dir: Path | None = None,
    ) -> str:
        folder = Path(cwd) if cwd else Path.cwd()
        root = Path(workspace_root) if workspace_root else folder
        job_id = f"job_{secrets.token_urlsafe(12)}"
        create = partial(
            _ActiveJob,
            job_id=job_id,
            command=command,
            capability=capability,
            directory=directory_label(root, folder),
            timeout_ms=timeout_ms,
            max_runtime_ms=max_runtime_ms,
            clock=self._clock,
            liveness_config=self._liveness_config,
            psutil_module=self._psutil_module,
            spill_dir=spill_dir if spill_dir is not None else self._spill_dir,
        )

        active = self._claim_slot(
            create, slot_wait_ms, obstacle=quick_read_obstacle(command, folder, root)
        )

        if progress is not None:
            progress.job_id = job_id
            self.subscribe_progress(progress)

        try:
            active.tmpdir = create_private_tmpdir()
            handle = self._pm.spawn(
                without_git_helpers(command) if active.quick else command,
                SpawnOptions(
                    cwd=cwd,
                    env=exec_child_env(folder, active.tmpdir, root),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    label=f"exec_job:{job_id}",
                ),
            )
            active.handle = handle
        except Exception as exc:
            with self._lock:
                self._running_jobs.pop(job_id, None)
            if active.tmpdir is not None:
                remove_private_tmpdir(active.tmpdir)
            self._teardown_progress_for_job(job_id)
            raise ExecJobError(job_id, f"Failed to spawn job: {exc}") from exc

        active.reader_threads = (
            self._spawn_daemon(
                partial(self._read_stream, active, handle.stdout, is_stdout=True),
                f"job-stdout-{job_id}",
            ),
            self._spawn_daemon(
                partial(self._read_stream, active, handle.stderr, is_stdout=False),
                f"job-stderr-{job_id}",
            ),
        )

        if self._background_sampler:
            active.watcher_thread = self._spawn_daemon(
                partial(self._watch_job, active, handle),
                f"job-watch-{job_id}",
            )
            active.runner_thread = self._spawn_daemon(
                partial(self._runner_loop, active), f"job-runner-{job_id}"
            )

        return job_id

    def _lookup_job_locked(self, job_id: str, capability: str) -> _ActiveJob | JobResult:
        active = self._running_jobs.get(job_id)
        if active is not None:
            if active.capability != capability:
                raise ExecJobError(
                    job_id,
                    f"capability mismatch: expected {active.capability}, got {capability}",
                )
            return active

        for res in reversed(self._finished_results):
            if res.job_id != job_id:
                continue
            expected_cap = self._finished_capabilities.get(job_id)
            if expected_cap is not None and expected_cap != capability:
                raise ExecJobError(
                    job_id,
                    f"capability mismatch: expected {expected_cap}, got {capability}",
                )
            return res
        raise ExecJobError(
            job_id,
            "unknown or expired job; process was killed or lost in server restart",
        )

    def extend(self, job_id: str, *, max_runtime_ms: int, capability: str) -> str | None:
        with self._lock:
            job = self._lookup_job_locked(job_id, capability)
            if isinstance(job, JobResult) or not job.running:
                return None
            return extend_limit(job, max_runtime_ms, self._clock())

    def wait(
        self,
        job_id: str,
        *,
        wait_ms: int,
        capability: str,
        progress: ProgressSubscription | None = None,
    ) -> JobSnapshot | JobResult:
        with self._lock:
            found = self._lookup_job_locked(job_id, capability)
            if isinstance(found, JobResult):
                return self._deliver_finished_locked(found)
            active = found
            self._note_session_is_polling_locked()
            uncharged_slot_wait_s = active.uncharged_slot_wait_s
            active.uncharged_slot_wait_s = 0.0

        if progress is not None:
            progress.job_id = job_id
            self.subscribe_progress(progress)

        try:
            wait_s = max(0.0, wait_ms / 1000.0 - uncharged_slot_wait_s)
            active.done_event.wait(timeout=wait_s)

            with self._lock:
                outcome = self._outcome_locked(active, "call exec_wait; do not re-run")
                if isinstance(outcome, JobSnapshot):
                    return outcome
                return self._deliver_finished_locked(outcome)
        finally:
            with self._lock:
                self._note_session_is_polling_locked()
            if progress is not None:
                self.unsubscribe_progress(progress.request_id)

    def _note_session_is_polling_locked(self) -> None:
        now = self._clock()
        for job in self._running_jobs.values():
            job.last_wait_time = now
            job.idle_unpolled_s = 0.0

    def _deliver_finished_locked(self, result: JobResult) -> JobResult:
        if result.job_id in self._delivered_job_ids:
            return dataclasses.replace(result, redelivered=True)
        self._delivered_job_ids.add(result.job_id)
        return result

    def cancel(self, job_id: str, *, capability: str) -> JobSnapshot | JobResult:
        with self._lock:
            found = self._lookup_job_locked(job_id, capability)
            if isinstance(found, JobResult):
                return found
            active = found
            active.cancelled = True

        self._kill_job(active, cause=None)
        active.done_event.wait(timeout=self._ending_job_wait_s)

        with self._lock:
            return self._outcome_locked(
                active, "the command is being stopped; call exec_wait for its result"
            )

    def _outcome_locked(self, job: _ActiveJob, instruction: str) -> JobSnapshot | JobResult:
        if not job.done_event.is_set():
            now = self._clock()
            return JobSnapshot(
                job_id=job.job_id,
                running=True,
                elapsed_s=max(0.0, now - job.start_time),
                output=self._render_job_output(job),
                verdict=job.latest_verdict,
                instruction=name_tools_for_connected_client(instruction),
                unpolled_limit=unpolled_limit_text(job) if job.running else "",
                remaining_s=remaining_s(job, now) if job.running else None,
                limit_warning=limit_warning(job, now) if job.running else None,
                directory=job.directory,
            )
        for result in reversed(self._finished_results):
            if result.job_id == job.job_id:
                return result
        return self._build_job_result(
            job, returncode=job.returncode, kill_cause=job.kill_cause, cancelled=job.cancelled
        )

    def shutdown_all(self, cause: KillCause = "session_end") -> None:
        with self._lock:
            self._shutdowns += 1
            active_list = list(self._running_jobs.values())

        stopped = [job for job in active_list if self._stop_command(job, cause)]
        for job in stopped:
            self._stop_leftovers(job)
        drain_readers(
            [reader for job in stopped for reader in job.reader_threads],
            [stream for job in stopped for stream in (job.stdout, job.stderr)],
            round_s=self._reader_drain_timeout_s,
            rounds=1,
        )
        for job in stopped:
            self._finish_job(job, job.returncode, cause)

        with contextlib.suppress(Exception):
            self._pm.shutdown_all_for_label("exec_job:")


def attach_progress_subscription(
    registry: ExecJobRegistry,
    *,
    request_id: str,
    progress_token: str | int,
    sink: Callable[[dict[str, object]], None],
    job_id: str,
) -> ProgressSubscription:
    sub = ProgressSubscription(
        request_id=request_id,
        progress_token=str(progress_token),
        sink=sink,
        job_id=job_id,
    )
    registry.subscribe_progress(sub)
    return sub


__all__ = [
    "ExecJobError",
    "ExecJobRegistry",
    "JobResult",
    "JobSnapshot",
    "KillCause",
    "ProgressSubscription",
    "attach_progress_subscription",
    "serialize_liveness_verdict",
]
