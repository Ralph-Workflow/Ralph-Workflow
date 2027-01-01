from __future__ import annotations

import re
import shlex
from difflib import get_close_matches
from itertools import dropwhile
from typing import TYPE_CHECKING, Final, NamedTuple

from ralph.mcp.tools._exec_forced_worktree_removal import Command, forced_removal_refusal
from ralph.mcp.tools._exec_heredoc import separate_heredoc_text
from ralph.mcp.tools._exec_vcs_scanner import (
    _GIT_BLOCKED_SUBCOMMANDS,
    GIT_OPTIONS_WITH_A_VALUE,
    RUNS_ANOTHER_COMMAND,
    as_the_shell_joins_it,
    check_version_control,
    literal_of,
    runs_a_shell,
    splits_words,
)
from ralph.mcp.tools.client_tool_names import name_tools_for_connected_client

if TYPE_CHECKING:
    from collections.abc import Iterator

    from ralph.mcp.tools._exec_directory import ExecDirectory

_READS: Final = frozenset(
    {
        "annotate",
        "archive",
        "blame",
        "branch",
        "cat-file",
        "check-attr",
        "check-ignore",
        "check-mailmap",
        "check-ref-format",
        "cherry",
        "column",
        "commit-tree",
        "count-objects",
        "describe",
        "diff",
        "diff-files",
        "diff-index",
        "diff-tree",
        "fmt-merge-msg",
        "for-each-ref",
        "format-patch",
        "fsck",
        "get-tar-commit-id",
        "grep",
        "hash-object",
        "help",
        "interpret-trailers",
        "log",
        "ls-files",
        "ls-remote",
        "ls-tree",
        "merge-base",
        "merge-file",
        "merge-tree",
        "mktree",
        "name-rev",
        "patch-id",
        "range-diff",
        "rev-list",
        "rev-parse",
        "shortlog",
        "show",
        "show-branch",
        "show-index",
        "show-ref",
        "status",
        "stripspace",
        "var",
        "verify-commit",
        "verify-tag",
        "version",
        "whatchanged",
        "write-tree",
    }
)
_ALLOWED_FORMS: Final[dict[str, re.Pattern[str]]] = {
    "bundle": re.compile(r"(?:verify|list-heads)\b.*"),
    "notes": re.compile(r"(?:(?:--ref[= ]\S+ )?(?:list|show)\b.*)?"),
    "read-tree": re.compile(r"(?!.*(?:^| )-\w*u).*"),
    "sparse-checkout": re.compile(r"list\b.*"),
    "submodule": re.compile(
        r"(?:(?:--quiet )?(?:status|summary|add|init)\b.*|update(?!.* --?f).* --init\b.*)?"
    ),
    "symbolic-ref": re.compile(r"(?:(?:-q|--quiet|--short|--no-recurse|--recurse) )*[^\s-]\S*"),
    "update-index": re.compile(r"(?!.*--(?:fo|rem)).*"),
}
_WHAT_WORKS: Final[dict[str, str]] = {
    "bundle": "git bundle verify",
    "checkout-index": "git show <commit>:<file> to read a file",
    "notes": "git notes show or git notes list",
    "read-tree": "git read-tree without -u, which leaves the files alone",
    "sparse-checkout": "git sparse-checkout list",
    "submodule": "git submodule status, add, or update --init",
    "symbolic-ref": "git symbolic-ref HEAD, which only reads",
    "update-index": "git update-index without --remove and --force-remove",
    "update-ref": "git rev-parse or git show-ref to read a ref",
}
_ASSIGNMENT: Final = re.compile(r"\w+=")
_ARRAY: Final = re.compile(r"(?<![^\s;|&(])(\w+)\+?=\(([^()]*)\)")
_EXPANDS: Final = re.compile(r"[$`]")
_FIELD_SEPARATOR: Final = re.compile(r"\$\{?IFS\b")
_BECOMES_GIT: Final = re.compile(r"(?:\S*/)?git\$.*|\$\{\w+:?[-=+](?:\S*/)?git\}")
_VARIABLE: Final = re.compile(r"\$(?:(\w+)|\{(\w+)(?:\[[@*]\])?\})")
_READS_ITS_WORDS_LATER: Final = frozenset({"xargs", "parallel", "find"})
_BETWEEN_COMMANDS: Final = re.compile(r"((?:[;|&)`\n]|(?<!\w)\()+)")
_KEPT: Final = re.compile(r"\0(\d+)\0")
_SUBSTITUTED: Final = re.compile(r"\$\(([^()]*)(?:\)|\Z)|`([^`]*)(?:`|\Z)")
_QUOTED_DELIMITER: Final = re.compile(r"<<-?[ \t]*['\"\\]")
_IS_NOT_PLAIN: Final = re.compile(r"[\s;|&<>\"']")
_NAME: Final = re.compile(r"[A-Za-z][\w-]*")
_HIDDEN_SUBCOMMAND: Final = (
    "A git command whose subcommand only appears when the shell expands a variable or a "
    "substitution is not allowed via `exec`, because it cannot be checked. Write git and its "
    "subcommand out, such as git log or git status, one command for each. Variables still work "
    "in the arguments, such as git show $commit or git -C $folder log."
)
_VALUE_FOLLOWS: Final = frozenset(
    {
        "-C",
        "-E",
        "-I",
        "-L",
        "-P",
        "-a",
        "-c",
        "-d",
        "-f",
        "-g",
        "-k",
        "-n",
        "-o",
        "-s",
        "-u",
        "-w",
        "--kill-after",
        "--signal",
    }
)


class _GitCall(NamedTuple):
    subcommand: str
    args: list[str]
    folders: list[str]
    hidden: bool


def refused_git_command(command: str | list[str], directory: ExecDirectory) -> str | None:
    commands = list(
        _in_a_script(command) if isinstance(command, str) else _without_a_shell(command)
    )
    for words in _with_the_command_filled_in(commands):
        reason = check_version_control(words[0], words[1:])
        if reason is not None:
            return reason
        commands.append(Command("(", words))
    for at, (_, words) in enumerate(commands):
        if _hides_its_subcommand(commands, at):
            return name_tools_for_connected_client(_HIDDEN_SUBCOMMAND)
        call = _git_call(words)
        if call is not None and call.subcommand == "git":
            return name_tools_for_connected_client(_repeated_name_refusal(words, call, directory))
        reason = None if call is None else _refusal(call, commands, at, directory)
        if reason is not None:
            return name_tools_for_connected_client(reason)
    return None


def _with_the_command_filled_in(commands: list[Command]) -> list[list[str]]:
    values: dict[str, list[str]] = {}
    for _, words in commands:
        for word in words:
            name, separator, value = word.partition("=")
            if separator and name.isidentifier():
                values.setdefault(name, []).append(value.removeprefix("$(").removesuffix(")"))
    filled: list[list[str]] = []
    for command in commands:
        words = _without_assignments(command.words)
        at = next((i for i, word in enumerate(words) if _VARIABLE.match(word)), None)
        if at is not None and _is_called(words[:at]):
            known = values.get(_VARIABLE.sub(r"\1\2", words[at]), [])
            filled += [[*value.split(), *words[at + 1 :]] for value in known]
    return [words for words in filled if any(w.rsplit("/", 1)[-1] == "git" for w in words)]


def _in_a_script(script: str) -> Iterator[Command]:
    shell_text, bodies = separate_heredoc_text(script) or (script, [])
    runs_the_bodies = False
    for command in _in_shell_text(shell_text):
        runs_the_bodies = runs_the_bodies or runs_a_shell(command.words)
        yield command
    for body in bodies:
        if runs_the_bodies:
            yield from _in_shell_text(body, before="(")
        elif _QUOTED_DELIMITER.search(script) is None:
            for inner in _substituted(body):
                yield from _in_shell_text(inner, before="(")


def _without_a_shell(words: list[str]) -> Iterator[Command]:
    kept: list[tuple[str, bool]] = []
    shown: list[str] = []
    for word in words:
        if _IS_NOT_PLAIN.search(word):
            shown.append(f"\0{len(kept)}\0")
            kept.append((word, False))
        else:
            shown.append(word)
    yield from _split(" ".join(shown), kept, before="")


def _in_shell_text(shell_text: str, *, before: str = "") -> Iterator[Command]:
    kept: list[tuple[str, bool]] = []

    def joined(match: re.Match[str]) -> str:
        literal = literal_of(match)
        if not splits_words(literal):
            return literal
        kept.append((literal, match.group().startswith(('"', '$"'))))
        return f"\0{len(kept) - 1}\0"

    def array(match: re.Match[str]) -> str:
        kept.append((f"$({_with_kept(match.group(2), kept)})", False))
        return f"{match.group(1)}=\0{len(kept) - 1}\0 "

    text = as_the_shell_joins_it(shell_text, joined)
    yield from _split(_ARRAY.sub(array, text), kept, before=before)


def _with_kept(text: str, kept: list[tuple[str, bool]]) -> str:
    def restored(match: re.Match[str]) -> str:
        return kept[int(match.group(1))][0]

    return _KEPT.sub(restored, text)


def _split(text: str, kept: list[tuple[str, bool]], *, before: str) -> Iterator[Command]:
    parts: list[str] = _BETWEEN_COMMANDS.split(text)
    for separator, piece in zip(["", *parts[1::2]], parts[::2], strict=True):
        before += separator
        words = [_with_kept(word, kept) for word in piece.split()]
        if not words:
            continue
        yield Command(before, words)
        before = ""
        numbers: list[str] = _KEPT.findall(piece)
        for literal, evaluated in (kept[int(number)] for number in numbers):
            inner = [literal] if runs_a_shell(words) else _substituted(literal) if evaluated else []
            for shell_text in inner:
                yield from _in_shell_text(shell_text, before="(")


def _substituted(text: str) -> list[str]:
    found: list[str] = []
    while (match := _SUBSTITUTED.search(text)) is not None:
        found.append(match.group(1) or match.group(2) or "")
        text = f"{text[: match.start()]}_{text[match.end() :]}"
    return found


def _without_assignments(words: list[str]) -> list[str]:
    return [word for word in words if word != "{" and not _ASSIGNMENT.match(word)]


def _hides_its_subcommand(commands: list[Command], at: int) -> bool:
    words = _without_assignments(commands[at].words)
    for position, word in enumerate(words):
        if _BECOMES_GIT.fullmatch(word):
            return _is_called(words[:position])
        if word.rsplit("/", 1)[-1] == "git":
            return _is_called(words[:position]) and _subcommand_expands(
                words[position + 1 :], if_missing=_opens_a_backtick(commands, at)
            )
    return False


def _subcommand_expands(rest: list[str], *, if_missing: bool) -> bool:
    value_follows = False
    for word in rest:
        if _FIELD_SEPARATOR.search(word):
            return True
        if value_follows:
            value_follows = False
        elif word in GIT_OPTIONS_WITH_A_VALUE:
            value_follows = True
        elif not word.startswith("-"):
            return _EXPANDS.search(word) is not None
        elif "=" not in word and _EXPANDS.search(word):
            return True
    return if_missing


def _opens_a_backtick(commands: list[Command], at: int) -> bool:
    if at + 1 == len(commands) or not commands[at + 1].before.startswith("`"):
        return False
    return sum(command.before.count("`") for command in commands[: at + 1]) % 2 == 0


def _git_call(words: list[str]) -> _GitCall | None:
    words = _without_assignments(words)
    at = next((i for i, word in enumerate(words) if word.rsplit("/", 1)[-1] == "git"), None)
    if at is None or not _is_called(words[:at]):
        return None
    rest, folders = words[at + 1 :], list[str]()
    while rest and rest[0].startswith("-"):
        if rest[0] == "-C" and len(rest) > 1:
            folders.append(rest[1])
        del rest[: 2 if rest[0] in GIT_OPTIONS_WITH_A_VALUE else 1]
    hidden = not _READS_ITS_WORDS_LATER.isdisjoint(words[:at])
    if hidden and not (rest and _NAME.fullmatch(rest[0])):
        return _GitCall("", [], folders, hidden)
    if not rest or not _NAME.fullmatch(rest[0]) or rest[1:2] == ["--help"]:
        return None
    return _GitCall(rest[0].lower(), rest[1:], folders, hidden)


def _is_called(before: list[str]) -> bool:
    if not before or before[-1] in {"-exec", "-execdir", "-ok", "-okdir"}:
        return True
    only_looks = "find" in before or ("command" in before and {"-v", "-V"} & set(before))
    if only_looks or before[0] not in RUNS_ANOTHER_COMMAND:
        return False
    return all(
        word in RUNS_ANOTHER_COMMAND
        or word.startswith("-")
        or word[0].isdigit()
        or earlier in _VALUE_FOLLOWS
        or (earlier == "flock" or ("flock" in before and "/" in word))
        for earlier, word in zip(["", *before], before, strict=False)
    )


def _refusal(
    call: _GitCall, commands: list[Command], at: int, directory: ExecDirectory
) -> str | None:
    subcommand, args, folders, hidden = call
    if subcommand in _READS or subcommand in _GIT_BLOCKED_SUBCOMMANDS:
        return None
    if subcommand in _ALLOWED_FORMS:
        hidden = hidden or any(_VARIABLE.search(arg) for arg in args)
    if hidden and (subcommand in _ALLOWED_FORMS or subcommand in {"", "worktree"}):
        return (
            f"{f'git {subcommand}'.rstrip()} is not allowed via `exec` when xargs, find or a "
            "variable fills in its words, because the check cannot see them. Write them out."
        )
    if subcommand == "worktree":
        return _worktree_refusal(args) or (
            forced_removal_refusal(args[1:], folders, commands, at, directory)
            if args[:1] == ["remove"]
            else None
        )
    form = _ALLOWED_FORMS.get(subcommand)
    if form is not None and form.fullmatch(" ".join(args)):
        return None
    return _not_allowed(subcommand)


def _repeated_name_refusal(words: list[str], call: _GitCall, directory: ExecDirectory) -> str:
    repeated_at = len(words) - len(call.args) - 1
    rest = list(dropwhile(lambda word: word == "git", call.args))
    right = [*words[:repeated_at], *rest]
    mistake = (
        "git git is not allowed via `exec`: the program name git is repeated as the first "
        "argument. Leave it out there"
    )
    left_out = _without_assignments(words) != words
    if not rest or left_out or any(_EXPANDS.search(word) for word in right):
        return f"{mistake}."
    refused = refused_git_command(right, directory)
    if refused is not None:
        return f"{mistake}. Without it the call is refused too: {refused}"
    return f"{mistake}. The right call: {shlex.join(right)}"


def _not_allowed(subcommand: str) -> str:
    works = _WHAT_WORKS.get(subcommand)
    reason = "can change the repository, so it is not allowed via `exec`"
    if works is None:
        similar = get_close_matches(subcommand, _READS, n=1)
        works = f"git {similar[0]}" if similar else "git_status, git_diff, git_log or git_show"
        reason = (
            "is not allowed via `exec`: either git has no such subcommand, or it is an alias or a "
            "command that can change the repository"
        )
    return (
        f"git {subcommand} {reason}. What works: {works}. "
        "Commits go through the pipeline's commit phase."
    )


def _worktree_refusal(args: list[str]) -> str | None:
    action = args[0] if args else "list"
    if action in {"list", "add", "remove"} or (
        action == "prune" and {"-n", "--dry-run"} & set(args)
    ):
        return None
    if action == "prune":
        return (
            "git worktree prune is not allowed via `exec`, because other runs use worktrees of "
            "this repository. After git worktree remove <path> nothing is left to do: git has "
            "already forgotten that worktree. git worktree prune --dry-run shows what is stale."
        )
    return (
        f"git worktree {action} is not allowed via `exec`, because other runs use worktrees of "
        "this repository. To remove a worktree of your own, use git worktree remove <path>."
    )


__all__ = ["refused_git_command"]
