from __future__ import annotations

from enum import StrEnum


class AliveBy(StrEnum):
    FRESH_PROGRESS = "fresh_progress"
    FRESH_HEARTBEAT_ONLY = "fresh_heartbeat_only"
    STALE_LABEL_ONLY = "stale_label_only"
    OS_DESCENDANT_ONLY_STALE_PROGRESS = "os_descendant_only_stale_progress"
    OS_DESCENDANT_BUSY = "os_descendant_busy"
    CHILD_TASK_ALIVE = "child_task_alive"
    CPU_IDLE_WHILE_ALIVE = "cpu_idle_while_alive"
    LOG_STALE_WHILE_ALIVE = "log_stale_while_alive"


__all__ = ["AliveBy"]
