from __future__ import annotations

import re
from typing import Final, NamedTuple

_HEREDOC: Final = re.compile(
    r"""<<(-?)[ \t]*((?:\\.|'[^'\n]*'|"[^"\n]*"|[^\s|&;<>()'"\\])+)""", re.DOTALL
)
_QUOTING: Final = re.compile(r"""['"\\]""")
_WORD: Final = re.compile(r"[^\s;|&<>()`'\"$\\{}]+")
_ESCAPED_IN_BACKTICKS: Final = re.compile(r"\\([$`\\])")
_IS_SYNTAX: Final = re.compile(
    r"if|then|elif|else|while|until|do|case|in|time|[!{]|[^()]*\)|[\w-]+\(\)"
)
_SHELL: Final = re.compile(r"(?:\S*/)?(?:ba|da|a|k|z)?sh")
_TEXT_FOLLOWS: Final = re.compile(r"-[A-Za-z]*c[A-Za-z]*")
_VALUE_FOLLOWS: Final = re.compile(r"[-+][A-Za-z]*[oO]|--rcfile|--init-file")
_ESCAPED_FOR_AN_OUTER_SHELL: Final = re.compile(r"\\([$`])")
_BEFORE_A_WORD: Final = " \t\n;|&("


class _Heredoc(NamedTuple):
    delimiter: str
    strips_tabs: bool
    is_literal: bool


class _ShellText:
    def __init__(self, text: str, *, knows_ansi_quotes: bool) -> None:
        self._text = text
        self._knows_ansi_quotes = knows_ansi_quotes
        self._at = 0
        self._word_start_known = (0, True)
        self._expansions = 0
        self._waiting: tuple[_Heredoc, ...] = ()
        self.scripts: tuple[str, ...] = ()

    def read(self) -> None:
        while self._at < len(self._text):
            self._commands(closing="")

    def read_as_quoted(self) -> None:
        while self._at < len(self._text):
            if self._text[self._at] == '"':
                self._at += 1
            else:
                self._one(quoted=True)

    def _commands(self, *, closing: str) -> None:
        depth = cases = 0
        while self._at < len(self._text):
            char = self._text[self._at]
            if char == ")" and closing and not depth and not cases:
                return
            if char in "()":
                depth = max(0, depth + (1 if char == "(" else -1))
                self._at += 1
                self._word_start_known = (self._at, True)
            elif char == "#" and self._starts_a_word():
                self._skip_to("\n")
            elif (word := _WORD.match(self._text, self._at)) is not None:
                cases += (
                    {"case": 1, "esac": -1}.get(word.group(), 0) if self._starts_a_word() else 0
                )
                cases = max(0, cases)
                self._at = word.end()
            else:
                self._one(quoted=False)

    def _starts_a_word(self) -> bool:
        known_at, starts = self._word_start_known
        return starts if known_at == self._at else self._text[self._at - 1] in _BEFORE_A_WORD

    def _one(self, *, quoted: bool) -> None:
        text, at = self._text, self._at
        if text[at] == "\\":
            joins_lines = text.startswith("\\\n", at) and self._starts_a_word()
            self._at += 2
            self._word_start_known = (self._at, joins_lines)
        elif text.startswith("${", at):
            self._at += 2
            self._expansions += 1
            self._until("}", quoted=quoted)
            self._expansions -= 1
        elif text.startswith("$(", at) or (not quoted and text.startswith(("<(", ">("), at)):
            self._substitution()
        elif text[at] == "`":
            self._backticks(quoted=quoted)
        elif text[at] == '"':
            self._at += 1
            self._until('"', quoted=True)
        elif quoted:
            self._at += 1
        else:
            self._one_outside_quotes()

    def _one_outside_quotes(self) -> None:
        text, at = self._text, self._at
        is_text = self._expansions > 0 or text.startswith("<<<", at)
        heredoc = None if is_text else _HEREDOC.match(text, at)
        if self._knows_ansi_quotes and text.startswith("$'", at):
            self._at += 2
            self._skip_ansi_quoted()
        elif text[at] == "'":
            self._at += 1
            self._skip_to("'")
            self._at += 1
        elif text.startswith("<<<", at):
            self._at += 3
        elif heredoc is not None:
            strips_tabs, delimiter = heredoc.groups()
            opened = _Heredoc(
                _QUOTING.sub("", delimiter),
                bool(strips_tabs),
                _QUOTING.search(delimiter) is not None,
            )
            self._waiting = (*self._waiting, opened)
            self._at = heredoc.end()
        else:
            self._at += 1
            if text[at] == "\n":
                self._heredoc_bodies()

    def _until(self, closing: str, *, quoted: bool) -> None:
        while self._at < len(self._text) and self._text[self._at] != closing:
            self._one(quoted=quoted)
        self._at += 1

    def _skip_to(self, end: str) -> None:
        found = self._text.find(end, self._at)
        self._at = len(self._text) if found < 0 else found

    def _skip_ansi_quoted(self) -> None:
        while self._at < len(self._text) and self._text[self._at] != "'":
            self._at += 2 if self._text[self._at] == "\\" else 1
        self._at += 1

    def _substitution(self) -> None:
        self._at += 2
        start = self._at
        before, self.scripts = self.scripts, ()
        outer = self._waiting, self._expansions
        self._waiting, self._expansions = (), 0
        self._commands(closing=")")
        self._waiting, self._expansions = outer
        self.scripts = (*before, self._text[start : self._at], *self.scripts)
        self._at += 1

    def _backticks(self, *, quoted: bool) -> None:
        self._at += 1
        start = self._at
        while self._at < len(self._text) and self._text[self._at] != "`":
            self._at += 2 if self._text[self._at] == "\\" else 1
        script = _ESCAPED_IN_BACKTICKS.sub(r"\1", self._text[start : self._at])
        if quoted:
            script = script.replace('\\"', '"')
        inner = _ShellText(script, knows_ansi_quotes=self._knows_ansi_quotes)
        inner.read()
        self.scripts = (*self.scripts, script, *inner.scripts)
        self._at += 1

    def _heredoc_bodies(self) -> None:
        for heredoc in self._waiting:
            start = self._at
            lines = self._text[start:].splitlines(keepends=True)
            end = start
            for line in lines:
                written = line.rstrip("\n")
                if (written.lstrip("\t") if heredoc.strips_tabs else written) == heredoc.delimiter:
                    self._at = end + len(line)
                    break
                end += len(line)
            else:
                self._at = end
            if not heredoc.is_literal:
                body = _ShellText(self._text[start:end], knows_ansi_quotes=self._knows_ansi_quotes)
                body.read_as_quoted()
                self.scripts = (*self.scripts, *body.scripts)
        self._waiting = ()


def substituted_scripts(script: str) -> list[str]:
    found: list[str] = []
    for knows_ansi_quotes in (False, True):
        text = _ShellText(script, knows_ansi_quotes=knows_ansi_quotes)
        text.read()
        found += [inner for inner in text.scripts if inner not in found]
    return found


def words_after_shell_syntax(words: list[str]) -> list[str]:
    rest = list(words)
    while rest and (rest[0].startswith("(") or _IS_SYNTAX.fullmatch(rest[0])):
        if rest[0] == "case" and "in" in rest:
            rest = rest[rest.index("in") :]
        rest[0] = "" if _IS_SYNTAX.fullmatch(rest[0]) else rest[0].lstrip("(")
        rest = rest if rest[0] else rest[1:]
    called = [word.rstrip(")") if word.count(")") > word.count("(") else word for word in rest]
    return [] if called == words else called


def shell_text(words: list[str]) -> str | None:
    if not words or _SHELL.fullmatch(words[0]) is None:
        return None
    is_next = is_value = False
    for word in words[1:]:
        if word.startswith(("-", "+")) and not is_value:
            is_next = is_next or _TEXT_FOLLOWS.fullmatch(word) is not None
            is_value = _VALUE_FOLLOWS.fullmatch(word) is not None
        elif is_value:
            is_value = False
        else:
            return word if is_next else None
    return None


def readings_of(text: str) -> list[str]:
    unescaped = _ESCAPED_FOR_AN_OUTER_SHELL.sub(r"\1", text)
    return [text] if unescaped == text else [text, unescaped]


__all__ = ["readings_of", "shell_text", "substituted_scripts", "words_after_shell_syntax"]
