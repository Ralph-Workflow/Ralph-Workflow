from __future__ import annotations

import re

_HEREDOC_OPENING = re.compile(r"""<<(-?)[ \t]*((?:\\.|'[^'\n]*'|"[^"\n]*"|[^\s|&;<>()'"\\])+)""")
_QUOTED_TEXT = re.compile(r"""\\.|'[^']*'|"(?:\\.|[^"\\])*\"""", re.DOTALL)
_QUOTE_CHARS = re.compile(r"""['"\\]""")
_OPERATORS = re.compile(r"[|&;<>]+")


def separate_heredoc_text(command: str) -> tuple[str, list[str]] | None:
    shell_text: list[str] = []
    bodies: list[str] = []
    waiting: list[tuple[str, bool]] = []
    position = 0
    while position < len(command):
        quoted = _QUOTED_TEXT.match(command, position)
        opening = _HEREDOC_OPENING.match(command, position)
        if command.startswith("<<<", position):
            end = position + 3
        elif quoted is not None:
            end = quoted.end()
        elif opening is not None:
            waiting.append((_QUOTE_CHARS.sub("", opening.group(2)), bool(opening.group(1))))
            end = opening.end()
        else:
            end = position + 1
        shell_text.append(command[position:end])
        position = end
        if waiting and shell_text[-1] == "\n":
            for delimiter, strips_tabs in waiting:
                body_end = _body_end(command, position, delimiter, strips_tabs=strips_tabs)
                if body_end is None:
                    return None
                bodies.append(command[position : body_end[0]])
                position = body_end[1]
            waiting.clear()
    if waiting or not bodies:
        return None
    return "".join(shell_text), bodies


def _body_end(
    command: str, start: int, delimiter: str, *, strips_tabs: bool
) -> tuple[int, int] | None:
    position = start
    for line in command[start:].splitlines(keepends=True):
        text = line.rstrip("\n")
        if (text.lstrip("\t") if strips_tabs else text) == delimiter:
            return position, position + len(line)
        position += len(line)
    return None


def heredoc_text_segments(bodies: list[str]) -> list[tuple[str, list[str]]]:
    pieces: list[str] = []
    for body in bodies:
        for line in _QUOTE_CHARS.sub("", body.replace("\\\n", " ")).split("\n"):
            pieces.extend(_OPERATORS.sub("\n", line).split("\n"))
            pieces.append(_OPERATORS.sub("_", line))
    worded = [piece.split() for piece in pieces if piece.strip()]
    return [(words[0], words[1:]) for words in worded]
