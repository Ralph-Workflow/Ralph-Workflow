from __future__ import annotations

import os
import re
import shlex
from pathlib import Path
from typing import TYPE_CHECKING, Final

from ralph.mcp.tools._exec_read_options import (
    DATE_OPTIONS,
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
_QUOTED: Final[re.Pattern[str]] = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"|\\.", re.DOTALL)
_ESCAPED: Final[re.Pattern[str]] = re.compile(r"\\[^\n]")
_EXPANSION: Final[re.Pattern[str]] = re.compile(r"`|\\\n|\$[\w{(@*#?!$-]")
_UNQUOTED: Final[re.Pattern[str]] = re.compile(r"(?:^|[\s|&;])[#*?\[]|\{\S*,")
_SIGNATURE_FIELD: Final[re.Pattern[str]] = re.compile(r"%[-+ ]?G")
_WILDCARD: Final[re.Pattern[str]] = re.compile(r"[*?\[]")
_GIT_GLOBALS: Final[tuple[str, ...]] = (
    "--no-pager",
    "--no-optional-locks",
    "-c",
    "diff.autoRefreshIndex=false",
    "-c",
    "gpg.program=false",
    "-c",
    "gpg.openpgp.program=false",
    "-c",
    "gpg.x509.program=false",
    "-c",
    "gpg.ssh.program=false",
)
_GIT_DIFF: Final[tuple[str, ...]] = ("--no-ext-diff", "--no-textconv", "--submodule=short")
_GIT_EXTRA: Final[dict[str, tuple[str, ...]]] = {
    "diff": _GIT_DIFF,
    "log": (*_GIT_DIFF, "--no-show-signature"),
    "show": (*_GIT_DIFF, "--no-show-signature"),
}
_GIT_FUNCTION: Final[str] = (
    "git() { subcommand=$1; shift; case $subcommand in "
    + " ".join(f'{name}) set -- {shlex.join(extra)} "$@";;' for name, extra in _GIT_EXTRA.items())
    + f' esac; command git {shlex.join(_GIT_GLOBALS)} "$subcommand" "$@"; }}\n'
)


def quick_read_obstacle(argv: Sequence[str], folder: Path, root: Path) -> str | None:
    match argv:
        case ["sh", "-c", source]:
            return _shell_obstacle(source, folder, root)
        case _:
            return _reader_obstacle(argv)


def without_git_helpers(argv: Sequence[str]) -> list[str]:
    match argv:
        case ["sh", "-c", source]:
            return ["sh", "-c", _GIT_FUNCTION + source]
        case ["git", subcommand, *arguments]:
            extra = _GIT_EXTRA.get(subcommand, ())
            return ["git", *_GIT_GLOBALS, subcommand, *extra, *arguments]
        case _:
            return list(argv)


def _shell_obstacle(source: str, folder: Path, root: Path) -> str | None:
    bare = _QUOTED.sub(_without_quotes, source)
    if _EXPANSION.search(bare) or _UNQUOTED.search(bare):
        return "it uses `$`, a backtick, a comment, a brace list or a leading wildcard"
    commands = _shell_commands(source)
    if commands is None:
        return "it uses a redirect, `&`, a line break or an open quote"
    match commands:
        case [["cd", target], *rest] if rest:
            if target[:1] in {"-", "~"} or _WILDCARD.search(target):
                return "its `cd` does not name one folder"
            if not _stays_inside(folder, target, root):
                return "its `cd` leaves the workspace"
            commands = rest
        case _:
            pass
    return next(filter(None, map(_reader_obstacle, commands)), None)


def _without_quotes(match: re.Match[str]) -> str:
    text = match[0]
    if text in {"''", '""'}:
        return ""
    inner = text[1:-1] if text[0] == '"' else text
    active = text[0] != "'" and _EXPANSION.search(_ESCAPED.sub("_", inner))
    return "`" if active else "_"


def _stays_inside(folder: Path, target: str, root: Path) -> bool:
    real = folder.resolve()
    landings = (
        real / target,
        Path(os.path.normpath(folder / target)),
        Path(os.path.normpath(real / target)),
    )
    inside = root.resolve()
    return all(landing.resolve().is_relative_to(inside) for landing in landings)


def _shell_commands(source: str) -> list[list[str]] | None:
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
                return None
            else:
                commands[-1].append(token)
    except ValueError:
        return None
    return commands


def _reader_obstacle(argv: Sequence[str]) -> str | None:
    if _is_reader(argv):
        return None
    name = " ".join(argv[: 2 if argv[:1] == ["git"] else 1])
    return f"`{name}` is not on its list of reads, or not with these arguments"


def _is_reader(argv: Sequence[str]) -> bool:
    match argv:
        case ["git", subcommand, *arguments] if not any(
            _INDEX_ENTRY.search(word) or _SIGNATURE_FIELD.search(word) for word in arguments
        ):
            options = GIT_OPTIONS.get(subcommand)
        case ["sed", "-n", script, *files]:
            return _SED_PRINT.fullmatch(script) is not None and _NO_OPTIONS.allow(files)
        case ["uniq", *arguments]:
            options = UNIQ_OPTIONS if all(word[:1] == "-" for word in arguments) else None
        case ["date", *arguments]:
            options = DATE_OPTIONS if all(word[:1] in {"-", "+"} for word in arguments) else None
        case ["rg", *_] if "RIPGREP_CONFIG_PATH" in os.environ:
            return False
        case [program, *arguments]:
            options = PROGRAM_OPTIONS.get(program)
        case _:
            return False
    return options is not None and options.allow(arguments)


__all__ = ["quick_read_obstacle", "without_git_helpers"]
