from __future__ import annotations

import time
from typing import TYPE_CHECKING

from ralph.mcp.tools._exec_job_text import directory_entry

if TYPE_CHECKING:
    import threading
    from collections.abc import Mapping, Sequence

    from ralph.mcp.tools._exec_jobs import JobSnapshot
    from ralph.mcp.tools.exec_stream_capture import StreamCapture
    from ralph.process.manager._liveness_assessor import LivenessVerdict


def serialize_liveness_verdict(verdict: LivenessVerdict | None) -> dict[str, object] | None:
    if verdict is None:
        return None
    return {
        "score": verdict.score,
        "pressure": verdict.pressure,
        "stall_window_s": verdict.stall_window_s,
        "strongest_rule": verdict.strongest_rule,
        "suspicious": verdict.suspicious,
        "verdict_kind": verdict.verdict_kind,
        "signals": verdict.signals,
        "elapsed_s": verdict.elapsed_s,
    }


def reply_output(output: Mapping[str, object]) -> dict[str, object]:
    left_out = {"stdout_shown", "stderr_shown"}
    if output.get("truncated"):
        left_out |= {"stdout", "stderr"}
    return {key: value for key, value in output.items() if key not in left_out}


def job_snapshot_payload(snapshot: JobSnapshot) -> dict[str, object]:
    return {
        "job_id": snapshot.job_id,
        "running": snapshot.running,
        "elapsed_s": snapshot.elapsed_s,
        **_time_left(snapshot),
        "output": reply_output(snapshot.output),
        "verdict": serialize_liveness_verdict(snapshot.verdict),
        "instruction": snapshot.instruction,
        "unpolled_limit": snapshot.unpolled_limit,
        **directory_entry(snapshot),
    }


def _time_left(snapshot: JobSnapshot) -> dict[str, object]:
    stated = {"remaining_s": snapshot.remaining_s, "limit_warning": snapshot.limit_warning}
    return {key: value for key, value in stated.items() if value is not None}


def drain_readers(
    readers: Sequence[threading.Thread],
    streams: Sequence[StreamCapture],
    *,
    round_s: float,
    rounds: int,
) -> None:
    give_up_at = time.monotonic() + rounds * round_s
    read_bytes = -1
    while (
        any(reader.is_alive() for reader in readers)
        and read_bytes != (read_bytes := sum(stream.total_bytes for stream in streams))
        and time.monotonic() < give_up_at
    ):
        round_ends_at = time.monotonic() + round_s
        for reader in readers:
            reader.join(timeout=max(0.0, round_ends_at - time.monotonic()))


def lost_job_output(error: Exception) -> dict[str, object]:
    lost = f"[The command ended, but its output could not be collected: {error}]"
    return {
        "stdout": lost,
        "stderr": "",
        "stdout_bytes": 0,
        "stderr_bytes": 0,
        "truncated": False,
        "stdout_spill_path": None,
        "stderr_spill_path": None,
        "preview": lost,
    }


def format_job_output(stdout: StreamCapture, stderr: StreamCapture) -> dict[str, object]:
    stdout_shown = stdout.reply_text("stdout")
    stderr_shown = stderr.reply_text("stderr")
    return {
        "stdout": stdout.shown_text(),
        "stderr": stderr.shown_text(),
        "stdout_shown": stdout_shown,
        "stderr_shown": stderr_shown,
        "stdout_bytes": stdout.total_bytes,
        "stderr_bytes": stderr.total_bytes,
        "truncated": stdout.is_long or stderr.is_long,
        "stdout_spill_path": None if stdout.path is None else str(stdout.path),
        "stderr_spill_path": None if stderr.path is None else str(stderr.path),
        "preview": "\n\n".join(
            f"{label}:\n{shown}"
            for label, shown in (("Stdout", stdout_shown), ("Stderr", stderr_shown))
            if shown
        ),
    }
