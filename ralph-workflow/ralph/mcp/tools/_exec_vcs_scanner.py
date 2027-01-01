from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol, runtime_checkable

from ralph.mcp.tools.client_tool_names import name_tools_for_connected_client

if TYPE_CHECKING:
    from collections import deque
    from collections.abc import Callable, Iterable, Iterator

_VCS_COMMANDS: frozenset[str] = frozenset({"git", "hg", "svn"})
_VCS_USAGE_PATTERN = re.compile(r"\b(" + "|".join(sorted(_VCS_COMMANDS)) + r")\b", re.IGNORECASE)
_GIT_BLOCKED_SUBCOMMANDS: frozenset[str] = frozenset(
    {
        "add",
        "am",
        "apply",
        "bisect",
        "branch",
        "checkout",
        "checkout-index",
        "cherry-pick",
        "clean",
        "clone",
        "commit",
        "config",
        "fetch",
        "gc",
        "init",
        "merge",
        "mv",
        "pull",
        "push",
        "rebase",
        "reflog",
        "remote",
        "reset",
        "restore",
        "revert",
        "rm",
        "stash",
        "switch",
        "tag",
        "update-ref",
    }
)
GIT_OPTIONS_WITH_A_VALUE: frozenset[str] = frozenset(
    {
        "-C",
        "-c",
        "--attr-source",
        "--config-env",
        "--exec-path",
        "--git-dir",
        "--namespace",
        "--shallow-file",
        "--work-tree",
    }
)
_GIT_BOOLEAN_GLOBAL_FLAGS: frozenset[str] = frozenset(
    {
        "-P",
        "--no-pager",
        "--bare",
        "--no-replace-objects",
        "--literal-pathspecs",
        "--glob-pathspecs",
        "--noglob-pathspecs",
        "--icase-pathspecs",
    }
)
_GIT_DIFF_OUTPUT_FLAGS: tuple[str, ...] = (
    "--output=",
    "--output",
    "-o=",
    "-o",
)
_GIT_DIFF_EXTERNAL_HELPER_FLAGS: tuple[str, ...] = (
    "--ext-diff",
    "--textconv",
    "--convience-diff",
)
_GIT_BRANCH_LIST_MODE_FLAG = re.compile(
    r"--(?:show-current|list|(?:(?:no-)?(?:contains|merged)|points-at)(?:=.*)?)"
)
_UP_TO_THE_NEXT_COMMAND = re.compile(r"(?:[^\"'\\`(;|&)\n]|(?<=[<>])[|&]|&(?=>))++(?=[;|&)`\n])")
_GIT_BRANCH_DISPLAY_FLAG = re.compile(r"--(?:all|remotes|verbose)|-v{0,2}[ar]v{0,2}|-v{1,2}")
_HARMLESS_REDIRECT = re.compile(
    r"""\\.|'[^']*'|"(?:\\.|[^"\\])*\""""
    r"|(?<![ \t])([ \t]*)(?<![^\s;|&(])(?<!\\.)[\d&]?(>(?:&\d|[ \t]*/dev/null))(?![^\s;|&)`])",
    re.DOTALL,
)
_OPERATOR_TEXT = re.compile(r"[|&;<>\n]+")
_SUBCOMMAND = re.compile(r"[^\s;|&<>()`\"']+")
_QUOTED_OR_ESCAPED = re.compile(
    r"""(?<![^\s;|&(])#[^\n]*|\\(.)|\$?'([^']*)'"""
    r"""|\$?"((?:\\.|[^"\\])*)\"""",
    re.DOTALL,
)
_REDIRECT = re.compile(r"[\d&]?(?:>[>|]?|<)&?[ \t]*[^\s;|&<>()]+")
_ESCAPED_IN_DOUBLE_QUOTES = re.compile(r'\\(?:\n|([$`"\\]))')
_SPLITS_WORDS = re.compile(r"[\s;|&<>()`\"']")
_OPERAND = r"[^\s;|&<>()`-][^\s;|&<>()`]*"
_READ_ENDS = r"[ \t]*(?:\Z|[;|)`\n]|&&)"
_CONFIG_SOURCE = (
    r"(?:--(?:global|local|system|worktree|show-origin|show-scope|null|(?:no-)?includes|name-only"
    r"|bool|int|path|type=\S+|file=\S+|blob=\S+)|-z|(?:-f|--file|--blob|--default)[ \t]+"
    rf"{_OPERAND})"
)
_TAG_LISTING = r"(?:-l|--list|-n\d*|--(?:no-)?(?:contains|merged)|--points-at)"
_ASKS_FOR_HELP = re.compile(rf"[ \t]+--help{_READ_ENDS}")
_REFLOG_OPTION = (
    r"(?:-\d+|-n\d*|--max-count=\d+|--oneline|--all|--(?:no-)?abbrev(?:-commit|=\d+)?"
    r"|--(?:date|since|until|after|before)=[\w:.%+-]+|--(?:format|pretty)=[\w%:.,/@+-]*)"
)
_REFLOG_OPERAND = r"(?:[\w%.@/][\w%:.,/@{}~^+-]*)"
_APPLY_REPORT = r"--(?:check|stat|numstat|summary)"
_APPLY_OPTION = (
    rf"(?:{_APPLY_REPORT}|-v|--verbose|-R|--reverse|-3|--3way|--cached|--index|--recount"
    r"|-p\d+|-C\d+|--whitespace=[\w-]+|--directory=[\w./-]+)"
)
_READ_FORMS: Final[dict[str, re.Pattern[str]]] = {
    "apply": re.compile(
        rf"(?:[ \t]+{_APPLY_OPTION})*[ \t]+{_APPLY_REPORT}[\"']*"
        rf"(?:[ \t]+(?:{_APPLY_OPTION}|-|(?![*?\[{{]){_OPERAND}))*{_READ_ENDS}"
    ),
    "config": re.compile(
        rf"[ \t]+(?:{_CONFIG_SOURCE}[ \t]+)*(?:--get(?:-all|-regexp|-urlmatch)?|--list|-l|get|list)"
        rf"[\"']*(?:[ \t]+(?:{_CONFIG_SOURCE}|{_OPERAND}))*{_READ_ENDS}"
    ),
    "reflog": re.compile(
        r"[ \t]*(?:\Z|[;|)]|&&)"
        rf"|[ \t]+(?:show|list|exists|{_REFLOG_OPTION})"
        rf"(?:[ \t]+(?:{_REFLOG_OPTION}|{_REFLOG_OPERAND}))*[ \t]*(?:\Z|[;|)\n]|&&)"
    ),
    "remote": re.compile(
        rf"(?:[ \t]+(?:-v|--verbose)[\"']*)?{_READ_ENDS}"
        rf"|[ \t]+(?:show|get-url)[\"']*(?:[ \t]+(?:-n|--all|--push|{_OPERAND}))*{_READ_ENDS}"
    ),
    "stash": re.compile(
        rf"[ \t]+(?:list|show)[\"']*(?:[ \t]+(?:-(?!-output)\S+|{_OPERAND}))*{_READ_ENDS}"
    ),
    "tag": re.compile(
        rf"{_READ_ENDS}|[ \t]+{_TAG_LISTING}[\"']*"
        rf"(?:[ \t]+(?:{_TAG_LISTING}|--(?:sort|format)=\S+|-i|{_OPERAND}))*{_READ_ENDS}"
    ),
}
_READ_FORM_NAMES: Final[dict[str, str]] = {
    "apply": "with --check, --stat, --numstat or --summary before the file name",
    "config": "--get or --list",
    "reflog": "show, list, exists or no subcommand, without quotes, variables or redirects "
    "and with options such as -n, --date, --format or --all",
    "remote": "-v, show or get-url",
    "stash": "list or show",
    "tag": "--list",
}
_ENDS_BEFORE_A_COMMAND = ";|&()`\n"
_NOTHING_HIDDEN_BEFORE_GIT = re.compile(
    r"\s*(?:(?:if|then|elif|else|while|until|do|!|time|\{)\s+|\w+=[^\s$<>]*\s+"
    r"|(?:[^\s$]*/)?(?:ba|da|k|z)?sh\s+-\w*c\s+)*(?:[^\s$]*/)?"
)
_HIDES_WORDS = re.compile(
    r"(?:^|[\s/])(?:xargs|parallel|find|alias|export|declare|typeset|local|readonly)\s|\w=$"
)
_FILLED_IN_BY_THE_SHELL = re.compile(r"\$[\w{(@*#?!$'\"-]|`")
_COMMAND_END = re.compile(r"[;)`\"']")
_SEARCH_COMMANDS: frozenset[str] = frozenset({"rg", "grep", "egrep", "fgrep"})
_OPTIONS_OF_THE_READ_TOOLS: Final[dict[str, re.Pattern[str]]] = {
    "status": re.compile(r"-(?:s|b|sb)|--(?:short|porcelain|branch)"),
    "diff": re.compile(r"-.*"),
    "log": re.compile(r"-\d+|-n\d*|--max-count(?:=\d+)?|--oneline"),
    "show": re.compile(r"(?!)"),
}
_NO_MATCH_EXIT_CODE = 1
_SEARCH_FLAGS_THAT_RUN_A_PROGRAM: tuple[str, ...] = ("--pre", "--hostname-bin")
_SEARCH_VALUE_FLAGS: frozenset[str] = frozenset(
    {"-A", "-B", "-C", "-d", "-g", "-m", "-t", "-T", "--glob", "--iglob", "--type", "--max-count"}
)
_SEARCH_PATTERN_FLAG = re.compile(r"-[A-Za-z]*e|--regexp")
_EVALUATED_SHELL_TEXT = re.compile(r"""[`\n]|\$[({'"]|[<>]\(|<<""")
_SHELL_INTERPRETERS: frozenset[str] = frozenset({"sh", "bash", "zsh", "dash", "ksh", "source", "."})
_RUNS_ITS_ARGUMENT: frozenset[str] = (_SHELL_INTERPRETERS - {".", "source"}) | {
    "ash",
    "eval",
    "fish",
    "su",
    "watch",
}
RUNS_ANOTHER_COMMAND: frozenset[str] = _RUNS_ITS_ARGUMENT | {
    "!",
    "if",
    "then",
    "elif",
    "else",
    "while",
    "until",
    "do",
    "time",
    "timeout",
    "env",
    "nohup",
    "nice",
    "ionice",
    "setsid",
    "stdbuf",
    "exec",
    "command",
    "builtin",
    "xargs",
    "parallel",
    "find",
    "flock",
    "sudo",
    "doas",
    "strace",
    "script",
    "uv",
    "npx",
}
_BRACES = re.compile(r"(?<![^\s;|&(])\{([^\s{},;|&()]+(?:,[^\s{},;|&()]*)+)\}(?![^\s;|&)])")
_COMMAND_START = re.compile(r"[;|&(){}`\n]")
_ASSIGNMENT = re.compile(r"\w+=")
_LONGEST_COMMAND_PREFIX = 400
_SCRIPT_EXTENSIONS = (".sh", ".bash", ".zsh", ".ksh")
_SCRIPT_SCAN_LIMIT_BYTES = 256 * 1024
_SHEBANG_PREFIX = b"#!"


def _extract_git_subcommand_and_args(remainder: str) -> tuple[str | None, str]:
    pos = 0
    length = len(remainder)
    while pos < length:
        while pos < length and remainder[pos].isspace():
            pos += 1
        if pos >= length:
            return None, remainder
        token_start = pos
        token_end = pos
        while token_end < length and not remainder[token_end].isspace():
            token_end += 1
        token = remainder[pos:token_end]
        pos = token_end
        if token in GIT_OPTIONS_WITH_A_VALUE:
            while pos < length and remainder[pos].isspace():
                pos += 1
            if pos < length:
                value_end = pos
                while value_end < length and not remainder[value_end].isspace():
                    value_end += 1
                pos = value_end
            continue
        if any(token.startswith(flag + "=") for flag in GIT_OPTIONS_WITH_A_VALUE):
            continue
        if token in _GIT_BOOLEAN_GLOBAL_FLAGS:
            continue
        if token.startswith("-") or token.isdigit():
            continue
        subcommand = _SUBCOMMAND.match(token)
        if subcommand is None:
            return token.lower(), remainder[pos:]
        return subcommand.group().lower(), remainder[token_start + subcommand.end() :]
    return None, remainder


def _scan_diff_flags_for_writes(args_text: str) -> str | None:
    pos = 0
    length = len(args_text)
    while pos < length:
        while pos < length and args_text[pos].isspace():
            pos += 1
        if pos >= length:
            return None
        arg_end = pos
        while arg_end < length and not args_text[arg_end].isspace():
            arg_end += 1
        flag_arg = args_text[pos:arg_end]
        pos = arg_end
        for prefix in _GIT_DIFF_OUTPUT_FLAGS:
            if prefix == "--output" and (
                flag_arg == "--output"
                or "--output=" in flag_arg
                or flag_arg.startswith("--output ")
            ):
                return flag_arg
            if prefix == "-o" and (
                flag_arg == "-o" or flag_arg.startswith("-o=") or flag_arg.startswith("-o ")
            ):
                return flag_arg
        for bad in _GIT_DIFF_EXTERNAL_HELPER_FLAGS:
            if bad in flag_arg:
                return bad
    return None


def _only_lists_branches(args_text: str) -> bool:
    if args_text.startswith((";", "|", "&", ")", "`")):
        return True
    list_mode = False
    of_this_command = _UP_TO_THE_NEXT_COMMAND.match(args_text)
    for token in (of_this_command.group() if of_this_command else args_text).split():
        parts: list[str] = _COMMAND_END.split(token.lstrip("\"'\\$"), maxsplit=1)
        flag = parts[0]
        if not flag.startswith("-"):
            if not list_mode:
                return False
            continue
        if _GIT_BRANCH_LIST_MODE_FLAG.fullmatch(flag):
            list_mode = True
        elif not _GIT_BRANCH_DISPLAY_FLAG.fullmatch(flag):
            return False
        if len(parts) > 1:
            break
    return True


def _in_front_of(text: str, position: int) -> str:
    return text[1 + max(text.rfind(end, 0, position) for end in _ENDS_BEFORE_A_COMMAND) : position]


def _only_reads(text: str, position: int, subcommand: str, args_text: str) -> bool:
    if _ASKS_FOR_HELP.match(args_text):
        return True
    form = _READ_FORMS.get(subcommand)
    read = form.match(args_text) if form is not None else None
    if read is None or not _NOTHING_HIDDEN_BEFORE_GIT.fullmatch(_in_front_of(text, position)):
        return False
    words = read.group()
    if words.endswith("`") and text.count("`", 0, position) % 2:
        words = words[:-1]
    return _FILLED_IN_BY_THE_SHELL.search(words) is None


def prepare_shell_text_for_policy(command: str) -> str:
    def replacement(match: re.Match[str]) -> str:
        blanks, operation = match.groups()
        if operation is not None:
            return f"{blanks}{operation}"
        literal = match.group().strip("\\'\"")
        if _OPERATOR_TEXT.fullmatch(literal):
            return f"' {literal}'"
        return match.group()

    return _HARMLESS_REDIRECT.sub(replacement, command)


def _drop_harmless_redirects(shell_text: str) -> str:
    def without_redirect(match: re.Match[str]) -> str:
        return match.group() if match.group(2) is None else ""

    return _HARMLESS_REDIRECT.sub(without_redirect, shell_text)


def _scan_text_for_vcs_violation(text: str, *, anywhere: bool = True) -> str | None:
    pos = 0
    while True:
        match = _VCS_USAGE_PATTERN.search(text, pos)
        if match is None:
            return None
        if not anywhere and not _starts_a_command(text, match.start()):
            pos = match.end()
            continue
        word = match.group(0).lower()
        if word in {"hg", "svn"}:
            return (
                f"VCS tool '{word}' is never allowed via `exec`. Use Ralph's "
                "git_* read tools for git reads; commits go through the "
                "pipeline's commit phase."
            )
        subcommand, args_text = _extract_git_subcommand_and_args(text[match.end() :])
        if subcommand == "branch":
            if not _only_lists_branches(args_text) or _HIDES_WORDS.search(
                _in_front_of(text, match.start())
            ):
                return (
                    "git branch may only list branches via `exec`: git branch "
                    "--show-current, git branch --contains, --merged or --points-at "
                    "<commit>, or git branch --list <pattern>, each also with -a, -r or "
                    "-vv. Ralph Workflow creates, moves and deletes branches itself."
                )
        elif subcommand in _GIT_BLOCKED_SUBCOMMANDS and not _only_reads(
            text, match.start(), subcommand, args_text
        ):
            reads = _READ_FORM_NAMES.get(subcommand)
            return (
                f"git subcommand '{subcommand}' is a high-risk version-control "
                "operation and is not allowed via `exec`. Commits go through "
                "the pipeline's commit phase."
                + (
                    f" Only reading works: git {subcommand} {reads}, called directly, not through "
                    "xargs, find or a variable, and with every word written out."
                    if reads
                    else ""
                )
            )
        if subcommand == "diff":
            bad_flag = _scan_diff_flags_for_writes(args_text)
            if bad_flag is not None:
                return (
                    f"git diff with output-writing or external-helper flag "
                    f"({bad_flag!r}) is not allowed via `exec`, nor in git_diff. "
                    "Leave the flag out."
                )
        pos = match.end()


def _as_one_word(literal: str) -> str:
    return _SPLITS_WORDS.sub("_", literal)


def splits_words(literal: str) -> bool:
    return _SPLITS_WORDS.search(literal) is not None


def _without_escapes(double_quoted: str) -> str:
    return _ESCAPED_IN_DOUBLE_QUOTES.sub(r"\1", double_quoted)


def _quoted_texts(shell_text: str) -> Iterator[str]:
    for quoted in _QUOTED_OR_ESCAPED.finditer(shell_text):
        text = literal_of(quoted)
        if len(text) > 1 and splits_words(text):
            yield text


def literal_of(match: re.Match[str]) -> str:
    groups: tuple[str | None, ...] = match.groups()
    escaped, single, double = groups
    if escaped is not None:
        return escaped.replace("\n", "")
    return single or _without_escapes(double or "")


def _with_braces_expanded(joined_text: str) -> str:
    def expanded(match: re.Match[str]) -> str:
        words: str = match.group(1)
        return words.replace(",", " ")

    return _BRACES.sub(expanded, joined_text)


def _joined_words(words: list[str]) -> str:
    joined = " ".join(map(_as_one_word, words))
    command = words[0].rsplit("/", 1)[-1]
    if command.startswith("{") or command in {"git", *RUNS_ANOTHER_COMMAND}:
        return _with_braces_expanded(joined)
    return joined


def _literal_as_one_word(match: re.Match[str]) -> str:
    return _as_one_word(literal_of(match))


def as_the_shell_joins_it(
    shell_text: str, joined: Callable[[re.Match[str]], str] = _literal_as_one_word
) -> str:
    return _with_braces_expanded(_REDIRECT.sub(" ", _QUOTED_OR_ESCAPED.sub(joined, shell_text)))


def _starts_a_command(text: str, position: int) -> bool:
    before = text[max(0, position - _LONGEST_COMMAND_PREFIX) : position]
    parts: list[str] = _COMMAND_START.split(before)
    words = parts[-1].split()
    if words and not before[-1].isspace() and not words.pop().endswith("/"):
        return False
    called = [word for word in words if not _ASSIGNMENT.match(word)]
    return not called or called[0] in RUNS_ANOTHER_COMMAND


def _first_violation(shell_texts: Iterable[str], *, anywhere: bool) -> str | None:
    for shell_text in shell_texts:
        reason = (
            _scan_text_for_vcs_violation(shell_text)
            or _scan_text_for_vcs_violation(as_the_shell_joins_it(shell_text), anywhere=anywhere)
            or _first_violation(_quoted_texts(shell_text), anywhere=False)
        )
        if reason is not None:
            return reason
    return None


def runs_a_shell(words: list[str]) -> bool:
    return any(word.rsplit("/", 1)[-1] in _RUNS_ITS_ARGUMENT for word in words)


def check_version_control(command: str, args: list[str]) -> str | None:
    words = [_drop_harmless_redirects(arg) if len(arg.split()) > 1 else arg for arg in args]
    reason = (
        _scan_text_for_vcs_violation(" ".join([command, *words]))
        or _scan_text_for_vcs_violation(_joined_words([command, *words]))
        or _first_violation(
            (word for word in words if _SPLITS_WORDS.search(word)),
            anywhere=runs_a_shell([command, *words]),
        )
    )
    return None if reason is None else name_tools_for_connected_client(reason)


def _search_pattern_positions(args: list[str]) -> list[int]:
    named: list[int] = []
    operands: list[int] = []
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--":
            operands.extend(range(index + 1, len(args)))
            break
        if _SEARCH_PATTERN_FLAG.fullmatch(arg):
            index += 1
            named.append(index)
        elif arg.startswith(("-e", "--regexp=")):
            named.append(index)
        elif arg in _SEARCH_VALUE_FLAGS:
            index += 1
        elif not arg.startswith("-"):
            operands.append(index)
        index += 1
    return named or operands[:1]


def _mask_search_pattern(command: str, args: list[str]) -> list[str]:
    if command.rsplit("/", 1)[-1] not in _SEARCH_COMMANDS or any(
        arg.startswith(_SEARCH_FLAGS_THAT_RUN_A_PROGRAM) for arg in args
    ):
        return args
    positions = _search_pattern_positions(args)
    return [
        _VCS_USAGE_PATTERN.sub("vcs", arg)
        if index in positions and _EVALUATED_SHELL_TEXT.search(arg) is None
        else arg
        for index, arg in enumerate(args)
    ]


def mask_search_patterns(
    shell_text: str | None, segments: list[tuple[str, list[str]]]
) -> list[tuple[str, list[str]]]:
    if shell_text is not None and _EVALUATED_SHELL_TEXT.search(shell_text) is not None:
        return segments
    return [(head, _mask_search_pattern(head, args)) for head, args in segments]


def _script_candidate_tokens(segments: list[tuple[str, list[str]]]) -> list[str]:
    candidates: list[str] = []
    for head, args in segments:
        candidates.append(head)
        head_key = head.strip().lower()
        if head_key.rsplit("/", 1)[-1] in _SHELL_INTERPRETERS:
            for arg in args:
                if not arg.startswith("-"):
                    candidates.append(arg)
                    break
    return candidates


def find_vcs_usage_in_scripts(
    segments: list[tuple[str, list[str]]], workspace_root: Path
) -> tuple[str, str] | None:
    for token in _script_candidate_tokens(segments):
        path = Path(token) if Path(token).is_absolute() else workspace_root / token
        try:
            if not path.is_file():
                continue
            with path.open("rb") as handle:
                head_bytes = handle.read(_SCRIPT_SCAN_LIMIT_BYTES)
        except OSError:
            continue
        if not (token.endswith(_SCRIPT_EXTENSIONS) or head_bytes.startswith(_SHEBANG_PREFIX)):
            continue
        script_text = head_bytes.decode("utf-8", errors="replace").replace("\x00", "")
        reason = _first_violation([_drop_harmless_redirects(script_text)], anywhere=True)
        if reason is not None:
            return token, "git/hg/svn"
    return None


def _git_subcommand(args: list[str]) -> str | None:
    return _extract_git_subcommand_and_args(" ".join(args))[0]


def search_found_nothing(
    segments: list[tuple[str, list[str]]], returncode: int, stderr: bytes
) -> bool:
    if returncode != _NO_MATCH_EXIT_CODE or stderr.strip() or len(segments) != 1:
        return False
    head, args = segments[0]
    program = head.rsplit("/", 1)[-1]
    return program in _SEARCH_COMMANDS or (program == "git" and _git_subcommand(args) == "grep")


def _a_git_tool_can_do_this(segments: list[tuple[str, list[str]]]) -> bool:
    match segments:
        case [(head, ["-C", _, *args] | args)] if head.strip().rsplit("/", 1)[-1] == "git":
            pass
        case _:
            return False
    if args[:1] in (["-P"], ["--no-pager"]):
        args = args[1:]
    if not args or args[0] not in _OPTIONS_OF_THE_READ_TOOLS:
        return False
    options = args[1 : args.index("--") if "--" in args else None]
    return all(
        _OPTIONS_OF_THE_READ_TOOLS[args[0]].fullmatch(word)
        for word in options
        if word.startswith("-")
    )


@runtime_checkable
class RemembersHints(Protocol):
    shown_hints: deque[str]


def exec_usage_hints(segments: list[tuple[str, list[str]]], session: object) -> list[str]:
    saw_grep = any(
        head.strip().lower().rsplit("/", 1)[-1] in {"grep", "egrep", "fgrep"}
        for head, _ in segments
    )
    hints: list[str] = []
    if _a_git_tool_can_do_this(segments):
        hints.append(
            "Note: the dedicated MCP read tools git_status, git_diff, "
            "git_log, and git_show are preferred for repository-state "
            "reads (typed schemas, bounded output, dedicated "
            "capabilities). Use `exec` only when shell-level processing "
            "is genuinely needed."
        )
    if saw_grep:
        hints.append(
            "Note: the MCP tool grep_files searches file contents with "
            "ripgrep, leaves out ignored files and never blocks on a named "
            "pipe — prefer it unless shell-level post-processing is required."
        )
    if isinstance(session, RemembersHints):
        hints = [hint for hint in hints if hint not in session.shown_hints]
        session.shown_hints.extend(hints)
    return [name_tools_for_connected_client(hint) for hint in hints]


__all__ = [
    "GIT_OPTIONS_WITH_A_VALUE",
    "RUNS_ANOTHER_COMMAND",
    "_GIT_BLOCKED_SUBCOMMANDS",
    "RemembersHints",
    "_scan_text_for_vcs_violation",
    "as_the_shell_joins_it",
    "check_version_control",
    "exec_usage_hints",
    "find_vcs_usage_in_scripts",
    "literal_of",
    "mask_search_patterns",
    "prepare_shell_text_for_policy",
    "runs_a_shell",
    "search_found_nothing",
    "splits_words",
]
