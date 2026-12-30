from __future__ import annotations

import json
import re

from ralph.project_policy._assessment_error import EvidenceParseError
from ralph.project_policy._command_outcome import CommandOutcome

_EVIDENCE_LINE_PREFIX: str = "RALPH-EVIDENCE:"

_REQUIRED_OUTCOME_KEYS: frozenset[str] = frozenset(
    {"command", "exit_code", "duration_seconds", "policy_content_hash"}
)
_PROOF_KEYS: frozenset[str] = frozenset(
    {"wiring", "guard", "probe", "seed_exit_code", "clean_exit_code"}
)
_RESIDUAL_KEYS: frozenset[str] = frozenset({"product_violation", "missing_dependency"})
_ALLOWED_OUTCOME_KEYS: frozenset[str] = _REQUIRED_OUTCOME_KEYS | _PROOF_KEYS | _RESIDUAL_KEYS
_MAX_EVIDENCE_LINES: int = 64
_MAX_COMMAND_LENGTH: int = 4096
_MAX_HASH_LENGTH: int = 128
_MAX_EXIT_CODE: int = 255

_EVIDENCE_LINE_RE = re.compile(r"^RALPH-EVIDENCE:\s*(.*?)\s*$")


def _exit_code(payload: dict[str, object], key: str) -> int:
    value = payload[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise EvidenceParseError(f"RALPH-EVIDENCE payload requires integer {key}")
    if value < 0 or value > _MAX_EXIT_CODE:
        raise EvidenceParseError(
            f"RALPH-EVIDENCE payload {key} {value} is outside the 0..255 range"
        )
    return value


def _text(payload: dict[str, object], key: str) -> str | None:
    if key not in payload:
        return None
    value = payload[key]
    if not isinstance(value, str) or not value.strip():
        raise EvidenceParseError(f"RALPH-EVIDENCE payload requires a non-empty string {key}")
    if len(value) > _MAX_COMMAND_LENGTH:
        raise EvidenceParseError(
            f"RALPH-EVIDENCE payload {key} exceeds {_MAX_COMMAND_LENGTH} characters"
        )
    return value.strip()


def _has_seed_proof(payload: dict[str, object]) -> bool:
    given = _PROOF_KEYS & payload.keys()
    if given and given != _PROOF_KEYS:
        raise EvidenceParseError(
            f"RALPH-EVIDENCE seed proof is missing: {', '.join(sorted(_PROOF_KEYS - given))}"
        )
    return bool(given)


def _check_residual(payload: dict[str, object], exit_code: int | None) -> None:
    if payload.keys() >= _RESIDUAL_KEYS:
        raise EvidenceParseError(
            "RALPH-EVIDENCE payload takes at most one of product_violation and missing_dependency"
        )
    if "missing_dependency" in payload and exit_code == 0:
        raise EvidenceParseError(
            "RALPH-EVIDENCE missing_dependency contradicts exit_code 0: the command ran"
        )


def _parse_single_line(line: str) -> CommandOutcome:
    match = _EVIDENCE_LINE_RE.match(line)
    if match is None:
        raise EvidenceParseError(f"line is not a well-formed RALPH-EVIDENCE: line: {line[:80]!r}")
    payload_text = match.group(1)
    try:
        payload: object = json.loads(payload_text)
    except json.JSONDecodeError as exc:
        raise EvidenceParseError(f"RALPH-EVIDENCE JSON payload is invalid: {exc.msg}") from exc
    if not isinstance(payload, dict):
        raise EvidenceParseError("RALPH-EVIDENCE payload must be a JSON object")
    typed_payload: dict[str, object] = payload
    keys = set(typed_payload.keys())
    unknown = keys - _ALLOWED_OUTCOME_KEYS
    if unknown:
        raise EvidenceParseError(f"RALPH-EVIDENCE payload has unknown keys: {sorted(unknown)[0]}")
    missing = _REQUIRED_OUTCOME_KEYS - keys
    if missing:
        raise EvidenceParseError(
            f"RALPH-EVIDENCE payload is missing required key: {sorted(missing)[0]}"
        )
    command = typed_payload["command"]
    if not isinstance(command, str) or not command.strip():
        raise EvidenceParseError("RALPH-EVIDENCE payload requires a non-empty string command")
    if len(command) > _MAX_COMMAND_LENGTH:
        raise EvidenceParseError(
            f"RALPH-EVIDENCE payload command exceeds {_MAX_COMMAND_LENGTH} characters"
        )
    has_proof = _has_seed_proof(typed_payload)
    exit_code = (
        None
        if has_proof and typed_payload["exit_code"] is None
        else _exit_code(typed_payload, "exit_code")
    )
    _check_residual(typed_payload, exit_code)
    duration = typed_payload["duration_seconds"]
    if isinstance(duration, bool) or not isinstance(duration, int | float):
        raise EvidenceParseError("RALPH-EVIDENCE payload requires numeric duration_seconds")
    if duration < 0:
        raise EvidenceParseError("RALPH-EVIDENCE payload duration_seconds must be non-negative")
    duration_seconds = float(duration)
    content_hash = typed_payload["policy_content_hash"]
    if not isinstance(content_hash, str) or not content_hash.strip():
        raise EvidenceParseError(
            "RALPH-EVIDENCE payload requires a non-empty string policy_content_hash"
        )
    if len(content_hash) > _MAX_HASH_LENGTH:
        raise EvidenceParseError(
            f"RALPH-EVIDENCE payload policy_content_hash exceeds {_MAX_HASH_LENGTH} characters"
        )
    outcome = CommandOutcome(
        command=command.strip(),
        exit_code=exit_code,
        duration_seconds=duration_seconds,
        policy_content_hash=content_hash.strip(),
        wiring=_text(typed_payload, "wiring"),
        guard=_text(typed_payload, "guard"),
        probe=_text(typed_payload, "probe"),
        seed_exit_code=_exit_code(typed_payload, "seed_exit_code") if has_proof else None,
        clean_exit_code=_exit_code(typed_payload, "clean_exit_code") if has_proof else None,
        product_violation=_text(typed_payload, "product_violation"),
        missing_dependency=_text(typed_payload, "missing_dependency"),
    )
    if outcome.missing_dependency is not None and has_proof and not outcome.proven_on_a_seed:
        raise EvidenceParseError(
            "RALPH-EVIDENCE missing_dependency hides a guard rail whose seed proof does not hold"
        )
    return outcome


def parse_execution_evidence(text: str) -> tuple[CommandOutcome, ...]:
    outcomes: list[CommandOutcome] = []
    for line in text.splitlines():
        if not line.startswith(_EVIDENCE_LINE_PREFIX):
            continue
        outcomes.append(_parse_single_line(line))
        if len(outcomes) > _MAX_EVIDENCE_LINES:
            raise EvidenceParseError(f"RALPH-EVIDENCE ledger exceeds {_MAX_EVIDENCE_LINES} lines")
    return tuple(outcomes)


def extract_evidence_section(artifact_text: str) -> str:
    lines = artifact_text.splitlines()
    start_idx: int | None = None
    for idx, line in enumerate(lines):
        if line.strip().lower() == "## execution evidence":
            start_idx = idx + 1
            break
    if start_idx is None:
        return ""
    end_idx = len(lines)
    for idx in range(start_idx, len(lines)):
        line = lines[idx]
        if line.startswith("## ") and idx > start_idx:
            end_idx = idx
            break
    return "\n".join(lines[start_idx:end_idx])


__all__ = [
    "extract_evidence_section",
    "parse_execution_evidence",
]
