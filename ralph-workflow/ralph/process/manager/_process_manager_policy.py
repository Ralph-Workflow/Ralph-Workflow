from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ProcessManagerPolicy:
    default_grace_period_s: float = 5.0
    kill_followup_timeout_s: float = 2.0
    kill_settle_timeout_s: float = 10.0
    log_events: bool = True
    terminal_history_limit: int = 256
    purge_on_init: bool = False
    enable_zombie_reaper: bool = True
    zombie_reaper_interval_s: float = 5.0
    max_listeners: int = 64
