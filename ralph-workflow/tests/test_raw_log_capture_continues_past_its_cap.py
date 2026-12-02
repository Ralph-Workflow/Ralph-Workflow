from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from ralph.agents.invoke.raw_transcript_attempt import (
    mark_raw_transcript_attempt_start,
    raw_transcript_attempt_text,
)
from ralph.config.enums import AgentTransport
from ralph.config.models import AgentConfig
from ralph.display.raw_overflow import (
    RawOverflowLog,
    close_all_raw_overflow_logs,
    raw_log_unit_id_for,
    reset_raw_overflow_path_state,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_CAP = 64


@pytest.fixture(autouse=True)
def _fresh_process_state() -> Iterator[None]:
    reset_raw_overflow_path_state()
    yield
    close_all_raw_overflow_logs()
    reset_raw_overflow_path_state()


def _config() -> AgentConfig:
    return AgentConfig(cmd="pi", transport=AgentTransport.PI, model="zai/glm-5.3-flash")


def _log(root: Path, cap: int = _CAP) -> RawOverflowLog:
    config = _config()
    return RawOverflowLog(root, raw_log_unit_id_for(config), model=config.model, max_bytes=cap)


def _previous(log: RawOverflowLog) -> Path:
    return log.path.with_name(f"{log.path.stem}.previous.log")


def test_a_log_that_reaches_its_cap_keeps_capturing_the_newest_output(tmp_path: Path) -> None:
    log = _log(tmp_path)
    lines = [f"line-{index:02d}-" + "x" * 20 for index in range(10)]

    assert all(log.append(line) for line in lines)
    log.flush()

    assert not log.is_disabled
    assert log.path.read_text(encoding="utf-8").splitlines()[-1] == lines[-1]
    assert log.path.stat().st_size <= _CAP
    assert _previous(log).stat().st_size <= _CAP


def test_a_single_line_longer_than_the_cap_is_skipped_and_capture_continues(
    tmp_path: Path,
) -> None:
    log = _log(tmp_path)

    assert log.append("y" * (_CAP * 2)) is False
    assert log.append("after") is True
    log.flush()

    assert not log.is_disabled
    assert log.path.read_text(encoding="utf-8") == "after\n"


def test_an_attempt_that_outlives_a_rotation_reads_the_fresh_file_from_its_start(
    tmp_path: Path,
) -> None:
    log = _log(tmp_path, cap=4096)
    log.append("earlier-attempt " + "e" * 3000)
    log.flush()
    mark_raw_transcript_attempt_start(tmp_path, _config())

    for index in range(5):
        log.append(f"attempt-line-{index} " + "a" * 900)
    log.flush()

    text = raw_transcript_attempt_text(tmp_path, _config())
    assert text.startswith("attempt-line-")
    assert "earlier-attempt" not in text
