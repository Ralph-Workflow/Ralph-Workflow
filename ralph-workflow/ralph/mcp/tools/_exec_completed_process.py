from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Self

if TYPE_CHECKING:
    from collections.abc import Mapping


@dataclass(frozen=True)
class _CompletedProcessAdapter:
    stdout: bytes
    stderr: bytes
    returncode: int
    truncated: bool = False

    @classmethod
    def from_job(cls, output: Mapping[str, object], returncode: int | None) -> Self:
        return cls(
            stdout=str(output.get("stdout_shown", output.get("stdout", ""))).encode("utf-8"),
            stderr=str(output.get("stderr_shown", output.get("stderr", ""))).encode("utf-8"),
            returncode=returncode or 0,
            truncated=bool(output.get("truncated")),
        )


def result_head(
    command: str, directory: str | None, returncode: int, *, found_nothing: bool = False
) -> str:
    ran = [f"Command: {command}", *([f"Directory: {directory}"] if directory else [])]
    if found_nothing:
        return "\n".join([*ran, f"Exit code: {returncode} (no match)"])
    status = f"Exit code: {returncode}"
    return "\n".join([status, *ran] if returncode != 0 else [*ran, status])
