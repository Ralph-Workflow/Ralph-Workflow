from __future__ import annotations

from typing import TYPE_CHECKING, Final, NamedTuple

from ralph.config._env import getenv

if TYPE_CHECKING:
    from collections.abc import Mapping

ANSWER_LIMIT_ENV: Final = "RALPH_MCP_ANSWER_LIMIT"


class AnswerLimit(NamedTuple):
    size: int
    lines: int

    def as_env(self) -> str:
        return f"{self.size}:{self.lines}"

    def fits(self, text: str) -> bool:
        return len(text.encode(errors="replace")) <= self.size and text.count("\n") < self.lines


def answer_limit(env: Mapping[str, str] | None = None) -> AnswerLimit | None:
    size, _, lines = (getenv(ANSWER_LIMIT_ENV, env) or "").partition(":")
    return AnswerLimit(int(size), int(lines)) if size.isdecimal() and lines.isdecimal() else None


__all__ = ["ANSWER_LIMIT_ENV", "AnswerLimit", "answer_limit"]
