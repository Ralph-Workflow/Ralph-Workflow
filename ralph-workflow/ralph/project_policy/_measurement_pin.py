from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from ralph.git.subprocess_runner import run_git
from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND
from ralph.mcp.artifacts.idempotent_write import write_text_if_changed
from ralph.project_policy import markers
from ralph.project_policy._volatile_evidence import (
    measurement_fact_key,
    refreshed_measurement_facts,
    refreshed_measurement_lines,
)
from ralph.project_policy.put_back_facts import RUN_TIMING, remember_put_back_facts

if TYPE_CHECKING:
    from pathlib import Path

    from ralph.project_policy.put_back_facts import PutBack


def _git_text(repo_root: Path, args: tuple[str, ...], label: str) -> str | None:
    result = run_git(args, cwd=repo_root, label=label)
    if result.returncode != 0:
        return None
    return result.stdout


def _head_fact_lines(head_text: str) -> dict[str, str]:
    lines: dict[str, str] = {}
    for line in head_text.splitlines():
        key = measurement_fact_key(line)
        if key is not None and key not in lines:
            lines[key] = line
    return lines


def _pin_file(repo_root: Path, rel_path: str, keys: set[str]) -> list[PutBack]:
    head_text = _git_text(repo_root, ("show", f"HEAD:{rel_path}"), "policy:pin-measurement-head")
    if head_text is None:
        return []
    head_lines = _head_fact_lines(head_text)
    path = repo_root / rel_path
    current = path.read_text(encoding="utf-8")
    out: list[str] = []
    notes: list[PutBack] = []
    for line in current.splitlines(keepends=True):
        key = measurement_fact_key(line)
        if key in keys and key in head_lines and line.rstrip("\n") != head_lines[key]:
            newline = "\n" if line.endswith("\n") else ""
            out.append(head_lines[key] + newline)
            notes.append((rel_path, f"`{key}`", head_lines[key], line.rstrip("\n")))
        else:
            out.append(line)
    if notes:
        write_text_if_changed(DEFAULT_FILE_BACKEND, path, "".join(out), encoding="utf-8")
    return notes


def _pin_lines(repo_root: Path, rel_path: str, pairs: list[tuple[str, str]]) -> list[PutBack]:
    path = repo_root / rel_path
    current = path.read_text(encoding="utf-8")
    notes: list[PutBack] = []
    lines = current.splitlines(keepends=True)
    for old, new in pairs:
        for index, line in enumerate(lines):
            if line.rstrip("\n") == new:
                lines[index] = old + ("\n" if line.endswith("\n") else "")
                notes.append((rel_path, RUN_TIMING, old, new))
                break
    if notes:
        write_text_if_changed(DEFAULT_FILE_BACKEND, path, "".join(lines), encoding="utf-8")
    return notes


def pin_measurement_facts(repo_root: Path) -> list[str]:
    diff = _git_text(
        repo_root,
        ("diff", "-U0", "--no-color", "--no-ext-diff", "HEAD", "--", markers.CANONICAL_DIR),
        "policy:pin-measurement-diff",
    )
    if not diff:
        return []
    refreshed = refreshed_measurement_facts(diff)
    by_file: dict[str, set[str]] = {}
    for entry in refreshed:
        rel_path, _sep, key = entry.partition(": ")
        by_file.setdefault(rel_path, set()).add(key)
    pinned: list[str] = []
    notes: list[PutBack] = []
    for rel_path, keys in sorted(by_file.items()):
        try:
            if put_back := _pin_file(repo_root, rel_path, keys):
                notes.extend(put_back)
                pinned.extend(f"{rel_path}: {key}" for key in sorted(keys))
        except (OSError, UnicodeDecodeError) as exc:
            logger.warning("measurement pin skipped {}: {}", rel_path, exc)
    line_pairs: dict[str, list[tuple[str, str]]] = {}
    for rel_path, old_line, new_line in refreshed_measurement_lines(diff):
        line_pairs.setdefault(rel_path, []).append((old_line, new_line))
    for rel_path, pairs in sorted(line_pairs.items()):
        try:
            restored = _pin_lines(repo_root, rel_path, pairs)
        except (OSError, UnicodeDecodeError) as exc:
            logger.warning("measurement pin skipped {}: {}", rel_path, exc)
            continue
        notes.extend(restored)
        pinned.extend(f"{rel_path}: re-recorded run timing" for _ in restored)
    if pinned:
        remember_put_back_facts(repo_root, notes)
        logger.info(
            "restored {} measured-figure fact(s) a development commit re-recorded: {}",
            len(pinned),
            ", ".join(pinned),
        )
    return pinned


__all__ = ["pin_measurement_facts"]
