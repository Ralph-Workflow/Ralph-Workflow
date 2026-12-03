from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Collection


def describe_termination_survivors(root_pid: int, survivor_pids: Collection[int]) -> str:
    if root_pid in survivor_pids:
        return f"Process {root_pid} survived graceful terminate, escalating to force kill"
    descendants = sorted(pid for pid in survivor_pids if pid != root_pid)
    listed = ", ".join(str(pid) for pid in descendants)
    return (
        f"Process {root_pid} exited on graceful terminate but {len(descendants)} "
        f"descendant(s) ({listed}) survived, escalating to force kill"
    )
