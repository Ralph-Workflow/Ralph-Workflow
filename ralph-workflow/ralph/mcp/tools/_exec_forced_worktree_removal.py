from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Final, NamedTuple

from ralph.mcp.artifacts.file_backend import DEFAULT_FILE_BACKEND

if TYPE_CHECKING:
    from ralph.mcp.tools._exec_directory import ExecDirectory

_FORCES: Final = re.compile(r"-f+|--f\w*")
_LITERAL: Final = re.compile(r"(?![~-])[^$`*?\[\]{}\\\n]+")
_VARIABLE: Final = re.compile(r"\$(?:([A-Za-z]\w*)|\{([A-Za-z]\w*)\})")
_CHANGES_BY_ITSELF: Final = frozenset(
    {
        "EPOCHREALTIME",
        "EPOCHSECONDS",
        "LINENO",
        "OLDPWD",
        "PWD",
        "RANDOM",
        "SECONDS",
        "SRANDOM",
    }
)
_LOOPS: Final = frozenset({"for", "while", "until", "select"})
_COMPOUND: Final = _LOOPS | {"if", "then", "elif", "else", "do", "case", "function", "{"}
_LEADING: Final = _COMPOUND | {"!", "time", "command", "builtin"}
_RUNS_UNSEEN_TEXT: Final = frozenset({"eval", "source", "."})
_MOVES: Final = _RUNS_UNSEEN_TEXT | {"cd", "pushd", "popd"}
_VALUE_FOLLOWS: Final = frozenset({"-b", "-B", "--reason"})
_WORDS_OF_A_PLAIN_CD: Final = 2
_ADDS: Final = ("git", "worktree", "add")


class Command(NamedTuple):
    before: str
    words: list[str]


def forced_removal_refusal(
    args: list[str],
    git_folders: list[str],
    commands: list[Command],
    at: int,
    directory: ExecDirectory,
) -> str | None:
    end = args.index("--") if "--" in args else len(args)
    targets = [arg for arg in args[:end] if not arg.startswith("-")] + args[end + 1 :]
    if len(targets) <= 1 and not any(_FORCES.fullmatch(arg) for arg in args[:end]):
        return None
    if not targets:
        return _uncertain("")
    try:
        may_have_run = _up_to(commands, at)
        folders = _folders(directory.path, git_folders, may_have_run)
        own = _worktree_of(directory.root)
        reasons = [_refusal(target, folders, own, may_have_run) for target in targets]
    except (OSError, RuntimeError, ValueError, IndexError):
        return _uncertain(targets[0])
    return next((reason for reason in reasons if reason is not None), None)


def _up_to(commands: list[Command], at: int) -> list[Command]:
    repeats = any(command.words[0] in _LOOPS for command in commands)
    later = commands[at + 1 :] if repeats else []
    return later + commands[: at + 1]


def _uncertain(target: str) -> str:
    return (
        f"{f'git worktree remove --force {target}'.rstrip()}: the check cannot tell for certain "
        "which folder this is. Write out the full path, or ./<name> for a folder below the "
        "current one, without a variable, a wildcard or a command in it, or leave out --force."
    )


def _refusal(target: str, folders: list[Path], own: Path, commands: list[Command]) -> str | None:
    names = [target] if _LITERAL.fullmatch(target) else _values(target, commands)
    paths = [path for name in names for path in _paths(name, folders)]
    if not paths or not all(_LITERAL.fullmatch(name) and _paths(name, folders) for name in names):
        return _uncertain(target)
    added = _is_added_before(target, commands)
    if all((added and _is_new(path)) or _may_be_removed(path, own) for path in paths):
        return None
    return (
        f"git worktree remove --force {target} is not allowed via `exec`: it works for a worktree "
        "in a temporary folder or inside your own worktree, not for one that is locked or holds "
        "the data of a run. Without --force it works elsewhere, as long as the folder is clean."
    )


def _paths(name: str, folders: list[Path]) -> list[Path]:
    if Path(name).is_absolute():
        return [Path(name)]
    return [folder / name for folder in folders] if name.split("/", 1)[0] in {".", ".."} else []


def _variable(target: str) -> str | None:
    names = {str(match.group(1) or match.group(2)) for match in _VARIABLE.finditer(target)}
    rest = _VARIABLE.sub("", target)
    if len(names) != 1 or names & _CHANGES_BY_ITSELF or (rest and not _LITERAL.fullmatch(rest)):
        return None
    return names.pop()


def _is_new(path: Path) -> bool:
    is_a_link = path.resolve() != path.parent.resolve() / path.name
    return ".." not in path.parts and not is_a_link and not DEFAULT_FILE_BACKEND.exists(path)


def _is_added_before(target: str, commands: list[Command]) -> bool:
    name = _variable(target)
    if name is None and not (_LITERAL.fullmatch(target) and Path(target).is_absolute()):
        return False
    for command in reversed(commands[:-1]):
        words = _plain_words(command)
        if tuple(words[:3]) == _ADDS and _first_operand(words[3:]) == target:
            return True
        if name is not None and _may_change(name, command.words):
            return False
    return False


def _first_operand(args: list[str]) -> str | None:
    return next(
        (
            arg
            for earlier, arg in zip(["", *args], args, strict=False)
            if not arg.startswith("-") and earlier not in _VALUE_FOLLOWS
        ),
        None,
    )


def _may_change(name: str, words: list[str]) -> bool:
    return words[0] in _RUNS_UNSEEN_TEXT or any(
        re.search(rf"(?<![\w${{/.-]){name}(?![\w/.-])", word) for word in words
    )


def _values(target: str, commands: list[Command]) -> list[str]:
    name = _variable(target)
    values: list[str] = []
    if name is None:
        return []
    for _, words in commands:
        if words[:3] == ["for", name, "in"]:
            values += words[3:]
        elif all(re.match(r"\w+=", word) for word in words):
            values += [word.partition("=")[2] for word in words if word.startswith(f"{name}=")]
        elif _may_change(name, words):
            return []
    variable = f"${name}" if f"${name}" in target else f"${{{name}}}"
    return [target.replace(variable, value) if value else "" for value in values]


def _folders(start: Path, git_folders: list[str], commands: list[Command]) -> list[Path]:
    folders = _folders_after_moving(start, commands)
    for name in git_folders:
        if not _LITERAL.fullmatch(name):
            return []
        folders = [folder / name for folder in folders]
    return folders


def _folders_after_moving(start: Path, commands: list[Command]) -> list[Path]:
    plain = list(map(_plain_words, commands))
    moves = [at for at, words in enumerate(plain) if words and words[0] in _MOVES]
    if not moves:
        return [start]
    at = moves[0]
    if len(moves) > 1 or plain[at][0] != "cd" or len(plain[at]) != _WORDS_OF_A_PLAIN_CD:
        return []
    name = plain[at][1]
    first_words = {command.words[0] for command in commands}
    if not _LITERAL.fullmatch(name) or (first_words & _LOOPS and not Path(name).is_absolute()):
        return []
    moved = Path(os.path.normpath(start.resolve() / name))
    separators = [command.before.strip("\n") for command in commands]
    surely = (
        not first_words & _COMPOUND
        and all(separator == "&&" or set(separator) <= {";", "\n"} for separator in separators)
        and set(separators[at + 1 :]) == {"&&"}
    )
    return [moved] if surely else [start, moved]


def _plain_words(command: Command) -> list[str]:
    words = list(command.words)
    while words and (words[0] in _LEADING or re.match(r"\w+=", words[0])):
        del words[0]
    return words


def _may_be_removed(target: Path, own: Path) -> bool:
    resolved = target.resolve()
    if any(kept.is_relative_to(resolved) for kept in (own, _main_checkout(own))):
        return False
    if (resolved / ".agent" / "raw").exists() or _is_locked(resolved):
        return False
    temporary = Path(tempfile.gettempdir()).resolve()
    return resolved.is_relative_to(own) or resolved.is_relative_to(temporary)


def _worktree_of(directory: Path) -> Path:
    resolved = directory.resolve()
    return next(
        (folder for folder in (resolved, *resolved.parents) if (folder / ".git").exists()), resolved
    )


def _git_folder(worktree: Path) -> Path:
    link = worktree / ".git"
    try:
        named = link.read_text(encoding="utf-8", errors="replace").removeprefix("gitdir:").strip()
    except OSError:
        return link
    return Path(os.path.normpath(worktree / named))


def _main_checkout(own: Path) -> Path:
    folder = _git_folder(own)
    return folder.parents[2] if folder.parent.name == "worktrees" else own


def _is_locked(worktree: Path) -> bool:
    return (_git_folder(worktree) / "locked").exists()


__all__ = ["Command", "forced_removal_refusal"]
