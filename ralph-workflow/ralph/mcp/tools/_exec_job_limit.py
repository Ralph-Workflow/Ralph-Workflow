from __future__ import annotations

from typing import TYPE_CHECKING, Final

import ralph.timeout_defaults as td
from ralph.mcp.explore._narrowing import is_int_or_float
from ralph.mcp.tools.client_tool_names import name_tools_for_connected_client

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ralph.mcp.tools._exec_jobs import JobResult, _ActiveJob
    from ralph.process.manager._liveness_assessor import LivenessWindow

_HARD_MAXIMUM_MS: Final[int] = int(td.EXEC_JOB_CEILING_MAX_S * 1000)


def parse_exec_max_runtime(params: Mapping[str, object]) -> int | None:
    raw = params.get("max_runtime_ms")
    if is_int_or_float(raw) and raw > 0:
        return min(int(raw), _HARD_MAXIMUM_MS)
    return None


def is_past_limit(job: _ActiveJob, now: float) -> bool:
    return now - job.start_time >= job.ceiling_ms / 1000.0


def remaining_s(job: _ActiveJob, now: float) -> int:
    return max(0, round(job.start_time + job.ceiling_ms / 1000.0 - now))


def note_own_work(job: _ActiveJob, window: LivenessWindow, now: float) -> None:
    config = job.liveness_config
    uses_cpu = window.cpu_ratio is not None and window.cpu_ratio >= config.cpu_busy_min
    uses_disk = window.io_bytes_per_s is not None and window.io_bytes_per_s >= config.io_kbps_active
    if uses_cpu or uses_disk:
        job.last_own_work_at = now


def _last_work(job: _ActiveJob) -> tuple[float, str] | None:
    signs = ((job.last_output_at, "output"), (job.last_own_work_at, "CPU or disk work"))
    return max(((at, sign) for at, sign in signs if at is not None), default=None)


def limit_warning(job: _ActiveJob, now: float) -> str | None:
    left = remaining_s(job, now)
    if left > td.EXEC_JOB_LIMIT_WARNING_S:
        return None
    ends = f"Only {left} s left: this job is then stopped, even if it is still working."
    if job.ceiling_ms >= _HARD_MAXIMUM_MS:
        return f"{ends} It has the longest limit there is, which cannot be extended."
    return name_tools_for_connected_client(
        f"{ends} If it needs longer, call exec_wait with a larger max_runtime_ms now. It is "
        f"the new total, counted from the start of the job, and at most {_HARD_MAXIMUM_MS}."
    )


def extend_limit(job: _ActiveJob, max_runtime_ms: int, now: float) -> str:
    asked_ms = min(max_runtime_ms, _HARD_MAXIMUM_MS)
    current = f"{job.ceiling_ms // 1000} s"
    if asked_ms <= job.ceiling_ms:
        return (
            f"The limit stays at {current}. max_runtime_ms is the new total, counted from the "
            "start of the job, and can only make it longer."
        )
    last_work = _last_work(job)
    if last_work is None or now - last_work[0] > td.EXEC_JOB_EXTENSION_WORK_WINDOW_S:
        since = "since its start" if last_work is None else f"for {now - last_work[0]:.0f} s"
        return (
            f"Not extended: the job has shown no output and no CPU or disk work {since}, so it may be "
            f"hanging. Its limit stays at {current}. An extension needs output or CPU or disk "
            f"work in the last {int(td.EXEC_JOB_EXTENSION_WORK_WINDOW_S)} s."
        )
    job.ceiling_ms = job.max_runtime_ms = asked_ms
    return f"Extended: the limit is now {asked_ms // 1000} s, counted from the start of the job."


def work_at_limit(job: _ActiveJob) -> str:
    last_work = _last_work(job)
    if last_work is None:
        return ""
    at, sign = last_work
    ago = max(0.0, job.last_sample_time - at)
    return f"last {sign} {ago:.0f} s before" if ago <= td.EXEC_JOB_EXTENSION_WORK_WINDOW_S else ""


def limit_kill_lines(result: JobResult) -> list[str]:
    ceiling_ms = result.ceiling_ms or 0
    if ceiling_ms >= _HARD_MAXIMUM_MS:
        remedy = "no limit can be longer than that, so split the work into smaller commands"
    else:
        remedy = (
            "start it again with a much larger max_runtime_ms, not with the same limit"
            f" (at most {_HARD_MAXIMUM_MS})"
        )
        if ceiling_ms < td.EXEC_JOB_CEILING_S * 1000:
            remedy += f", or leave max_runtime_ms out for {int(td.EXEC_JOB_CEILING_S)} s"
    if result.work_at_limit:
        state = f"It was still working ({result.work_at_limit}). {remedy[0].upper()}{remedy[1:]}."
    else:
        state = (
            "It had shown no output and no CPU or disk work for at least "
            f"{int(td.EXEC_JOB_EXTENSION_WORK_WINDOW_S)} s, or since its start, so it may have "
            f"been hanging: find out why first. If it only needs more time, {remedy}."
        )
    return [state, _where_the_output_is(result.output)]


def _where_the_output_is(output: Mapping[str, object]) -> str:
    files = [
        str(path)
        for name in ("stdout_spill_path", "stderr_spill_path")
        if (path := output.get(name)) is not None
    ]
    if files:
        return f"Its whole output is in {' and '.join(files)}."
    return "Its whole output is below." if output.get("preview") else "It wrote no output."


__all__ = [
    "extend_limit",
    "is_past_limit",
    "limit_kill_lines",
    "limit_warning",
    "note_own_work",
    "parse_exec_max_runtime",
    "remaining_s",
    "work_at_limit",
]
