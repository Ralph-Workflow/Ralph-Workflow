from __future__ import annotations

import re
import shlex
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_ASSIGNMENT: Final[re.Pattern[str]] = re.compile(r"[A-Za-z_]\w*\+?=")
_HAS_A_VALUE_THE_SHELL_BUILDS: Final[re.Pattern[str]] = re.compile(r"[$`(]")
_PROGRAM: Final[re.Pattern[str]] = re.compile(r"[\w./+-]{1,60}")
_SHELLS: Final[frozenset[str]] = frozenset({"bash", "dash", "sh", "zsh"})
_RUNS_ITS_ARGUMENT: Final[re.Pattern[str]] = re.compile(r"-[a-z]*c")
_MAX_NESTED_SHELLS: Final[int] = 3
_LONGEST_READ_COMMAND: Final[int] = 20_000


class OpenCommand:
    def __init__(self) -> None:
        self._name = ""
        self._started_at: float | None = None
        self._process_is_gone: Callable[[], bool] | None = None

    @property
    def is_open(self) -> bool:
        return self._started_at is not None

    def start(
        self, name: str, now: float, *, process_is_gone: Callable[[], bool] | None = None
    ) -> None:
        self._name = name
        self._started_at = now
        self._process_is_gone = process_is_gone

    def end(self) -> None:
        self._started_at = None
        self._process_is_gone = None

    def may_still_run(self) -> bool:
        return self.is_open and not (self._process_is_gone is not None and self._process_is_gone())

    def facts(self, now: float) -> dict[str, object]:
        if self._started_at is None:
            return {}
        return {
            "open_command": self._name,
            "open_command_seconds": round(max(0.0, now - self._started_at), 1),
        }


def program_name(command: object) -> str | None:
    if not isinstance(command, str) or len(command) > _LONGEST_READ_COMMAND:
        return None
    text = command
    try:
        for _ in range(_MAX_NESTED_SHELLS):
            words = _words(text)
            program = _first_program(words)
            if program is None or program.rpartition("/")[2] not in _SHELLS:
                return program
            if _RUNS_ITS_ARGUMENT.fullmatch(next(words, "")) is None:
                return program
            text = next(words, "")
    except ValueError:
        return None
    return None


def _words(text: str) -> Iterator[str]:
    words = shlex.shlex(text, posix=True, punctuation_chars=False)
    words.whitespace_split = True
    words.commenters = ""
    return iter(words)


def _first_program(words: Iterator[str]) -> str | None:
    for word in words:
        if _ASSIGNMENT.match(word) is None:
            return word if _PROGRAM.fullmatch(word) is not None else None
        if _HAS_A_VALUE_THE_SHELL_BUILDS.search(word) is not None:
            return None
    return None


__all__ = ["OpenCommand", "program_name"]
