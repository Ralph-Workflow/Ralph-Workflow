from __future__ import annotations

import re
import shlex
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Sequence

_LOOKUP_OPTIONS: Final[frozenset[str]] = frozenset({"-v", "-V"})
_WRAPPERS: Final[frozenset[str]] = frozenset({"builtin", "command", "exec", "time"})
_STATE_BUILTINS: Final[frozenset[str]] = frozenset(
    {".", "alias", "cd", "eval", "export", "set", "shopt", "source", "ulimit", "umask", "unset"}
)
_INLINE_SCRIPT: Final[re.Pattern[str]] = re.compile(
    r"(?:^|[\s/])(?:ba|z|da|k)?sh\s+(?:-\S+\s+)*-\w*c\s"
)
_VARIABLE: Final[re.Pattern[str]] = re.compile(r"\$\{?[A-Za-z_]")


def uses_variable(command: str) -> bool:
    inline_script = _INLINE_SCRIPT.search(command)
    end = inline_script.end() if inline_script else len(command)
    in_single = in_double = escaped = False
    for index, char in enumerate(command[:end]):
        if escaped:
            escaped = False
        elif char == "\\" and not in_single:
            escaped = True
        elif char == "'" and not in_double:
            in_single = not in_single
        elif char == '"' and not in_single:
            in_double = not in_double
        elif not in_single and _VARIABLE.match(command, index):
            return True
    return False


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


__all__ = ["builtin_hint", "lookup_shell_source", "uses_variable"]
