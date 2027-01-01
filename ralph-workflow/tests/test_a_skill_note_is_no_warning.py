from __future__ import annotations

import threading
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from loguru import logger

from ralph.cli.commands import run as run_module
from ralph.skills import upstream

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_UP_TO_DATE = "the universal skills are up to date (v1)"
_ALREADY_THERE = "antislop: preserved; the user already has this skill in an agent skill root"
_UNREADABLE = "obra/superpowers: the upstream release could not be read"
_WAIT_SECONDS = 5.0


@pytest.fixture(autouse=True)
def _own_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, folder in (("HOME", "home"), ("XDG_CONFIG_HOME", "xdg"), ("XDG_CACHE_HOME", "cache")):
        monkeypatch.setenv(name, str(tmp_path / folder))
    monkeypatch.delenv("RALPH_DISABLE_SKILL_UPDATES", raising=False)


@pytest.fixture
def logged() -> Iterator[list[tuple[str, str]]]:
    lines: list[tuple[str, str]] = []
    sink = logger.add(
        lambda message: lines.append((message.record["level"].name, message.record["message"])),
        level="INFO",
    )
    yield lines
    logger.remove(sink)


def _start(monkeypatch: pytest.MonkeyPatch, root: Path, outcome: upstream.UpdateOutcome) -> None:
    workers: list[threading.Thread] = []
    updated = threading.Event()

    def update(**_kwargs: object) -> upstream.UpdateOutcome:
        workers.append(threading.current_thread())
        updated.set()
        return outcome

    monkeypatch.setattr(upstream, "maybe_update_universal_skills", update)
    run_module.sync_shipped_skills_on_pipeline_run(root)
    assert updated.wait(timeout=_WAIT_SECONDS)
    workers[0].join(timeout=_WAIT_SECONDS)


def _about_universal_skills(lines: list[tuple[str, str]]) -> list[tuple[str, str]]:
    return [line for line in lines if line[1].startswith("Universal skill update:")]


def test_notes_share_one_info_line(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    logged: list[tuple[str, str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    said = (_ALREADY_THERE, _UP_TO_DATE)
    outcome = upstream.UpdateOutcome(
        status="up-to-date", preserved=("antislop",), messages=said, notes=said
    )

    _start(monkeypatch, tmp_path, outcome)

    assert _about_universal_skills(logged) == [
        ("INFO", f"Universal skill update: {_ALREADY_THERE}; {_UP_TO_DATE}")
    ]
    assert "Universal skill update" not in capsys.readouterr().out


def test_a_problem_is_one_warning_beside_the_note(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    logged: list[tuple[str, str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    outcome = upstream.UpdateOutcome(
        status="failed", messages=(_UNREADABLE, _UP_TO_DATE), notes=(_UP_TO_DATE,)
    )

    _start(monkeypatch, tmp_path, outcome)

    assert _about_universal_skills(logged) == [
        ("INFO", f"Universal skill update: {_UP_TO_DATE}"),
        ("WARNING", f"Universal skill update: {_UNREADABLE}"),
    ]
    assert "Universal skill update" not in capsys.readouterr().out


def _update(status: int) -> upstream.UpdateOutcome:
    return upstream.maybe_update_universal_skills(
        enabled=True,
        now=datetime(2026, 1, 1, tzinfo=UTC),
        http=lambda _url, _timeout: (status, b""),
    )


def test_an_update_tried_today_already_is_a_note() -> None:
    _update(500)
    again = _update(500)

    assert again.notes == again.messages != ()


def test_a_release_that_cannot_be_read_is_no_note() -> None:
    outcome = _update(500)

    assert outcome.messages
    assert outcome.notes == ()
