from __future__ import annotations

import shlex
from typing import TYPE_CHECKING

import ralph.timeout_defaults as td
from ralph.mcp.tools._exec_job_stop import idle_unpolled_limit_s
from ralph.mcp.tools.client_tool_names import name_tools_for_connected_client

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ralph.mcp.tools._exec_jobs import JobResult, JobSnapshot, _ActiveJob

_COMMAND_LABEL_CHARS = 200


def stopped_background_note(result: JobResult) -> str | None:
    if result.stopped_background_processes == 0:
        return None
    return name_tools_for_connected_client(
        "Note: this command finished with work still running in the background, and that work "
        "was stopped. `&` and `nohup` do not outlive a command here. Run long work in the "
        "foreground: after 45s you get a job_id and the work continues while you keep calling "
        "exec_wait."
    )


def directory_entry(job: JobResult | JobSnapshot) -> dict[str, object]:
    return {"directory": job.directory} if job.directory else {}


def command_label(command: Sequence[str], directory: str | None = None) -> str:
    text = command[-1] if tuple(command[-3:-1]) == ("sh", "-c") else shlex.join(command)
    label = " ".join(text.split())
    if len(label) > _COMMAND_LABEL_CHARS:
        label = f"{label[:_COMMAND_LABEL_CHARS]}…"
    return f"{label} (in {directory})" if directory else label


def extra_slot_text(obstacle: str | None) -> str:
    if obstacle is None:
        return "The extra slot for short reads is taken as well; it is free again within seconds."
    return (
        f"The extra slot for short reads did not take this command: {obstacle}. It takes plain "
        "reads joined by `|`, `&&` or `;`, for example `cd sub/folder && git status --short | "
        "head -20`; run each file of a loop as its own command."
    )


def unpolled_limit_text(job: _ActiveJob) -> str:
    abandon_s = int(td.EXEC_JOB_ABANDON_S)
    stall_s = job.timeout_ms // 1000
    if job.max_runtime_ms is None:
        limit = (
            f"If no exec_wait call arrives at all, it is stopped after {int(td.EXEC_JOB_UNPOLLED_MAX_S)}"
            " s, because it has no max_runtime_ms."
        )
        stall = f"its timeout_ms of {stall_s} s limits that even while you poll"
        remedy = "start it with max_runtime_ms, at least 3600000, and call"
        polled = (
            f" Even while you poll it, it is stopped after {int(td.EXEC_NO_PROGRESS_WINDOW_S)} s "
            "without output, file activity or new processes, however busy its CPU is."
        )
    else:
        limit = (
            "Without any exec_wait call it may run that long only while it shows output, file "
            f"activity or new processes: {abandon_s + int(td.EXEC_NO_PROGRESS_WINDOW_S)} s without "
            "them and without a call end it, however busy its CPU is."
        )
        stall = f"its timeout_ms of {stall_s} s limits that once you stop polling for {abandon_s} s"
        remedy = "call"
        polled = ""
    return name_tools_for_connected_client(
        f"This job is stopped at its limit of {job.ceiling_ms // 1000} s, even if it is still "
        f"working and you call exec_wait. {limit} It is stopped sooner if it "
        f"shows no work and no exec_wait call arrives for {int(idle_unpolled_limit_s(job))} s, or "
        f"for {abandon_s} s when a new command needs its slot. Waiting for a lock or a slot counts "
        f"as no work, and {stall}. If the command has to wait long, {remedy} exec_wait at least "
        f"every {abandon_s} s.{polled}"
    )
