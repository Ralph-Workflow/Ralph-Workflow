from __future__ import annotations

import hashlib

import pytest

from ralph.testing.skill_text_history import history_problems, parse_history

pytestmark = pytest.mark.timeout_seconds(5)

_OLD = hashlib.sha256(b"old").hexdigest()
_NEW = hashlib.sha256(b"new").hexdigest()


def _problems(text: str, now: tuple[str, ...], committed: tuple[str, ...]) -> list[str]:
    return history_problems(texts={"s": text}, history={"s": now}, committed={"s": committed})


def test_a_changed_skill_needs_a_new_entry() -> None:
    (problem,) = _problems("new", (_OLD,), (_OLD,))

    assert f'append "{_NEW}"' in problem


@pytest.mark.parametrize("now", [(_NEW,), (_NEW, _OLD, _NEW)])
def test_a_committed_entry_stays(now: tuple[str, ...]) -> None:
    (problem,) = _problems("new", now, (_OLD,))

    assert "only append" in problem


def test_a_retired_skill_keeps_its_entry() -> None:
    (problem,) = history_problems(texts={}, history={}, committed={"s": (_OLD,)})

    assert "only append" in problem


@pytest.mark.parametrize("now", [(_OLD, _NEW), (_OLD, _NEW, _OLD, _NEW)])
def test_an_appended_text_is_fine(now: tuple[str, ...]) -> None:
    assert _problems("new", now, (_OLD,)) == []


def test_the_committed_file_is_read_without_running_it() -> None:
    source = f'SHIPPED_SKILL_TEXTS: Final[dict[str, tuple[str, ...]]] = {{"s": ("{_OLD}",)}}\n'

    assert parse_history(source) == {"s": (_OLD,)}
    assert parse_history("") == {}
