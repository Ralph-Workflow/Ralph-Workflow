from __future__ import annotations

from typing import TYPE_CHECKING, Final

from loguru import logger

from ralph.display.line_sanitizer import strip_terminal_control
from ralph.git.secret_content import redact_secrets
from ralph.git.subprocess_runner import GitRunOptions, run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import (
    atomic_write_text_if_changed,
    write_text_if_changed,
)

if TYPE_CHECKING:
    from pathlib import Path

GATE_OUTPUT_PATH: Final[str] = ".agent/publication_gate/output.log"
_IGNORE_EVERYTHING_HERE: Final[str] = "*\n"
_TRACKED_LOOKUP_TIMEOUT_SECONDS: Final[float] = 30.0
GATE_OUTPUT_LIMIT_BYTES: Final[int] = 10 * 1024 * 1024


def readable_gate_output(raw: str) -> str:
    lines = raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return redact_secrets("\n".join(strip_terminal_control(line) for line in lines))


def _within_limit(output: str, limit_bytes: int) -> str:
    data = output.encode("utf-8", errors="replace")
    if len(data) <= limit_bytes:
        return data.decode("utf-8")
    half = limit_bytes // 2
    head = data[:half].decode("utf-8", errors="ignore")
    tail = data[-half:].decode("utf-8", errors="ignore")
    return f"{head}\n... {len(data) - 2 * half} bytes left out here ...\n{tail}"


def _is_tracked(root: Path) -> bool:
    lookup = run_git(
        ("ls-files", "--error-unmatch", "--", GATE_OUTPUT_PATH),
        cwd=root,
        label="publication-gate-output-tracked",
        options=GitRunOptions(timeout=_TRACKED_LOOKUP_TIMEOUT_SECONDS),
    )
    return lookup.returncode == 0


def keep_gate_output(
    root: Path, heading: str, output: str, *, limit_bytes: int = GATE_OUTPUT_LIMIT_BYTES
) -> str:
    destination = root / GATE_OUTPUT_PATH
    try:
        if _is_tracked(root):
            logger.warning(
                "The publication gate output is not kept: {} is tracked by git, so it could end "
                "up in a commit; run `git rm --cached` on it",
                GATE_OUTPUT_PATH,
            )
            return ""
        destination.parent.mkdir(parents=True, exist_ok=True)
        write_text_if_changed(
            DEFAULT_FILE_BACKEND, destination.with_name(".gitignore"), _IGNORE_EVERYTHING_HERE
        )
        atomic_write_text_if_changed(
            DEFAULT_FILE_BACKEND,
            destination,
            f"{heading}\n\n{_within_limit(output, limit_bytes)}",
            tmp_path=destination.with_suffix(".tmp"),
        )
    except (OSError, RuntimeError) as exc:
        logger.warning("The publication gate output could not be kept: {}", exc)
        return ""
    return GATE_OUTPUT_PATH


__all__ = [
    "GATE_OUTPUT_LIMIT_BYTES",
    "GATE_OUTPUT_PATH",
    "keep_gate_output",
    "readable_gate_output",
]
