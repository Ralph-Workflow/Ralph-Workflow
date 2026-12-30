from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class _CompletedProcessAdapter:
    stdout: bytes
    stderr: bytes
    returncode: int
    truncated: bool = False


def result_head(
    command: str, directory: str | None, returncode: int, *, found_nothing: bool = False
) -> str:
    ran = [f"Command: {command}", *([f"Directory: {directory}"] if directory else [])]
    if found_nothing:
        return "\n".join([*ran, f"Exit code: {returncode} (no match)"])
    status = f"Exit code: {returncode}"
    return "\n".join([status, *ran] if returncode != 0 else [*ran, status])
