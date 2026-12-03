from __future__ import annotations

from datetime import UTC, datetime

from loguru import logger

from ralph.process.manager import (
    ProcessEvent,
    ProcessRecord,
    ProcessStatus,
    loguru_event_listener,
)


def _emitted(terminal_reason: str | None) -> list[str]:
    records: list[str] = []
    sink_id = logger.add(
        lambda message: records.append(str(message)), level="DEBUG", format="{level}:{message}"
    )
    try:
        record = ProcessRecord(
            pid=85749,
            pgid=85749,
            command=("agy", "--print"),
            cwd=None,
            started_at=datetime.now(tz=UTC),
            status=ProcessStatus.KILLED,
            label="invoke:attempt:agy",
            returncode=1,
        )
        loguru_event_listener(
            ProcessEvent(
                record=record,
                previous_status=ProcessStatus.RUNNING,
                new_status=ProcessStatus.KILLED,
                timestamp=datetime.now(tz=UTC),
                terminal_reason=terminal_reason,
            )
        )
    finally:
        logger.remove(sink_id)
    return records


def test_an_agent_stopped_because_it_completed_is_logged_as_info_with_the_reason() -> None:
    lines = _emitted("interactive_completion")

    assert len(lines) == 1
    assert lines[0].startswith("INFO:")
    assert "interactive_completion" in lines[0]


def test_an_agent_torn_down_after_its_attempt_is_logged_as_info() -> None:
    lines = _emitted("operator_cancellation")

    assert len(lines) == 1
    assert lines[0].startswith("INFO:")


def test_a_kill_without_a_recorded_reason_is_still_a_warning() -> None:
    lines = _emitted(None)

    assert len(lines) == 1
    assert lines[0].startswith("WARNING:")


def test_a_kill_for_an_exhausted_quota_is_still_a_warning() -> None:
    lines = _emitted("quota_exhausted")

    assert len(lines) == 1
    assert lines[0].startswith("WARNING:")
