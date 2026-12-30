from __future__ import annotations

import os
import re
import shlex
from typing import TYPE_CHECKING, Final

from ralph.mcp.tools._exec_read_options import (
    GIT_OPTIONS,
    PROGRAM_OPTIONS,
    UNIQ_OPTIONS,
    ReadOptions,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

_OPERATORS: Final[str] = "|&;<>\n"
_SEPARATORS: Final[frozenset[str]] = frozenset({"|", "||", "&&", ";"})
_INDEX_ENTRY: Final[re.Pattern[str]] = re.compile(r"(?:^|[\^.]):")
_NO_OPTIONS: Final[ReadOptions] = ReadOptions()
_SED_PRINT: Final[re.Pattern[str]] = re.compile(r"[\d,;$p\s]+")


def is_quick_read(argv: Sequence[str]) -> bool:
    match argv:
        case ["sh", "-c", source]:
            commands = _shell_commands(source)
            return bool(commands) and all(_is_reader(command) for command in commands)
        case _:
            return _is_reader(argv)


def _shell_commands(source: str) -> list[list[str]]:
    if "`" in source or "$(" in source:
        return []
    lexer = shlex.shlex(source, posix=True, punctuation_chars=_OPERATORS)
    lexer.whitespace = " \t"
    lexer.whitespace_split = True
    lexer.commenters = ""
    commands: list[list[str]] = [[]]
    try:
        for token in lexer:
            if token in _SEPARATORS:
                commands.append([])
            elif token and all(char in _OPERATORS for char in token):
                return []
            else:
                commands[-1].append(token)
    except ValueError:
        return []
    return commands


def _is_reader(argv: Sequence[str]) -> bool:
    match argv:
        case ["git", subcommand, *arguments] if not any(map(_INDEX_ENTRY.search, arguments)):
            options = GIT_OPTIONS.get(subcommand)
        case ["sed", "-n", script, *files]:
            return _SED_PRINT.fullmatch(script) is not None and _NO_OPTIONS.allow(files)
        case ["uniq", *arguments]:
            options = UNIQ_OPTIONS if all(word[:1] == "-" for word in arguments) else None
        case ["rg", *_] if "RIPGREP_CONFIG_PATH" in os.environ:
            return False
        case [program, *arguments]:
            options = PROGRAM_OPTIONS.get(program)
        case _:
            return False
    return options is not None and options.allow(arguments)


__all__ = ["is_quick_read"]
