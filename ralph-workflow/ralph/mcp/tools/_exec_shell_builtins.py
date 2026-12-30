from __future__ import annotations

import shlex
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Sequence

_LOOKUP_OPTIONS: Final[frozenset[str]] = frozenset({"-v", "-V"})
_WRAPPERS: Final[frozenset[str]] = frozenset({"builtin", "command", "exec", "time"})
_STATE_BUILTINS: Final[frozenset[str]] = frozenset(
    {".", "alias", "cd", "eval", "export", "set", "shopt", "source", "ulimit", "umask", "unset"}
)


def lookup_shell_source(tokens: Sequence[str]) -> str | None:
    match tokens:
        case ["type", _, *_]:
            return shlex.join(tokens)
        case ["command", option, _, *_] if option in _LOOKUP_OPTIONS:
            return shlex.join(tokens)
        case _:
            return None


def builtin_hint(command: str, failure: BaseException | None) -> str:
    if not isinstance(failure, FileNotFoundError):
        return ""
    if command in _WRAPPERS:
        return (
            f". {command!r} is a shell builtin or keyword, not a program. "
            f"Run the command without {command!r}."
        )
    if command in _STATE_BUILTINS:
        return (
            f". {command!r} is a shell builtin, not a program, and each call starts a new process, "
            "so it would not affect later calls. Put it in the same command as the program that "
            "needs it: 'cd dir && make', '. ./env.sh && make', 'A=1 make'."
        )
    return ""


__all__ = ["builtin_hint", "lookup_shell_source"]
