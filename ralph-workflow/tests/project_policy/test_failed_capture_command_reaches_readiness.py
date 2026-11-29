from __future__ import annotations

from typing import TYPE_CHECKING

from ralph.project_policy import markers
from ralph.project_policy.capture_failure_record import (
    check_recorded_capture_failure,
    forget_capture_failure,
    record_capture_failure,
)
from ralph.visual.policy_facts import DESIGN_SYSTEM_POLICY_RELPATH
from ralph.workspace.memory import MemoryWorkspace

if TYPE_CHECKING:
    from pathlib import Path

_POLICY = "# Design system\n\nRALPH-FACT: design_capture_command: npm run visual:capture\n"
_REJECTION = (
    "renderer exited with returncode=1: capture_visual: unknown argument(s): /. "
    "Run with --help for the documented flags."
)


def _workspace_with_policy(tmp_path: Path, policy: str = _POLICY) -> MemoryWorkspace:
    (tmp_path / DESIGN_SYSTEM_POLICY_RELPATH).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / DESIGN_SYSTEM_POLICY_RELPATH).write_text(policy, encoding="utf-8")
    workspace = MemoryWorkspace()
    workspace.write(DESIGN_SYSTEM_POLICY_RELPATH, policy)
    return workspace


def _carry_record(tmp_path: Path, workspace: MemoryWorkspace) -> None:
    record = tmp_path / markers.CAPTURE_FAILURE_REL_PATH
    if record.exists():
        workspace.write(markers.CAPTURE_FAILURE_REL_PATH, record.read_text(encoding="utf-8"))


def test_a_capture_command_that_rejects_its_arguments_becomes_a_readiness_finding(
    tmp_path: Path,
) -> None:
    workspace = _workspace_with_policy(tmp_path)
    record_capture_failure(tmp_path, "npm run visual:capture", _REJECTION)
    _carry_record(tmp_path, workspace)

    findings = check_recorded_capture_failure(workspace)

    assert len(findings) == 1
    finding = findings[0]
    assert finding.requirement_id.startswith(markers.ID_CMD_UNUSABLE)
    assert finding.path == DESIGN_SYSTEM_POLICY_RELPATH
    assert "unknown argument(s): /" in finding.missing_evidence
    assert "last argument" in finding.required_outcome
    assert "RALPH_CAPTURE_TARGET" in finding.required_outcome


def test_recording_a_failure_invalidates_a_cached_ready_policy(tmp_path: Path) -> None:
    _workspace_with_policy(tmp_path)
    cache = tmp_path / markers.CACHE_REL_PATH
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text('{"status": "ready"}', encoding="utf-8")

    record_capture_failure(tmp_path, "npm run visual:capture", _REJECTION)

    assert not cache.exists()


def test_changing_the_design_policy_retires_the_recorded_failure(tmp_path: Path) -> None:
    workspace = _workspace_with_policy(tmp_path)
    record_capture_failure(tmp_path, "npm run visual:capture", _REJECTION)
    _carry_record(tmp_path, workspace)
    workspace.write(
        DESIGN_SYSTEM_POLICY_RELPATH,
        "# Design system\n\nRALPH-FACT: design_capture_command: npm run visual:capture --\n",
    )

    assert check_recorded_capture_failure(workspace) == []


def test_a_successful_capture_forgets_the_failure(tmp_path: Path) -> None:
    _workspace_with_policy(tmp_path)
    record_capture_failure(tmp_path, "npm run visual:capture", _REJECTION)

    forget_capture_failure(tmp_path)

    assert not (tmp_path / markers.CAPTURE_FAILURE_REL_PATH).exists()


def test_no_recorded_failure_means_no_finding(tmp_path: Path) -> None:
    workspace = _workspace_with_policy(tmp_path)

    assert check_recorded_capture_failure(workspace) == []
