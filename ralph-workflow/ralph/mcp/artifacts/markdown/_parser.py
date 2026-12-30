from __future__ import annotations

import itertools
import re
from typing import cast

from ralph.mcp.artifacts.markdown._diagnostic import Diagnostic
from ralph.mcp.artifacts.markdown._document import ParsedDocument
from ralph.mcp.artifacts.markdown._parsed_block import ParsedBlock
from ralph.mcp.artifacts.markdown._parsed_item import ParsedItem
from ralph.mcp.artifacts.markdown._parsed_line import ParsedLine
from ralph.mcp.artifacts.markdown._parsed_section import ParsedSection

_FRONTMATTER_FIELD = re.compile(r"^(?P<key>[A-Za-z][A-Za-z0-9_-]*): (?P<value>\S(?:.*\S)?)$")
_HEADING = re.compile(r"^(?P<marks>#{1,6}) (?P<name>\S(?:.*\S)?)$")
_BLOCK_HEADING = re.compile(
    r"^(?P<marks>#{3,6}) \[(?P<identifier>[A-Za-z][A-Za-z0-9_-]*)\] "
    r"(?P<title>\S(?:.*\S)?)$"
)
_ITEM = re.compile(
    r"^- (?:(?P<checked>\[[ xX]\]) )?\[(?P<identifier>[A-Za-z][A-Za-z0-9_-]*)\] (?P<text>\S(?:.*\S)?)$"
)
_LIST_PREFIX = re.compile(r"^- (?:\[[ xX]\] )?")

_PARSER_ROUTING_CONSUMER = (
    "blocking because the artifact spec registry "
    "(ralph/mcp/artifacts/markdown/registry.py) routes the parsed markdown "
    "structure to the registered validator and a parser-level error blocks "
    "routing"
)

_MISPLACED_FRONTMATTER = Diagnostic(
    1,
    None,
    "MD002",
    "repair this first: the document must begin with '---' on line 1, then the 'key: value' "
    "frontmatter fields, then a closing '---'; " + _PARSER_ROUTING_CONSUMER + "; resolve by "
    "adding the missing fence and removing everything before it, blank lines and code fences too",
)


def _read_frontmatter(
    lines: list[str],
    frontmatter: dict[str, str],
    frontmatter_lines: dict[str, int],
    diagnostics: list[Diagnostic],
) -> tuple[int, bool]:
    if lines and lines[0] == "---":
        return _parse_frontmatter(lines, frontmatter, frontmatter_lines, diagnostics), False
    misplaced = _has_misplaced_frontmatter(lines)
    if misplaced:
        diagnostics.append(_MISPLACED_FRONTMATTER)
    return 0, misplaced


def _has_misplaced_frontmatter(lines: list[str]) -> bool:
    preamble = itertools.takewhile(lambda line: not line.startswith("## "), lines)
    return any(line == "---" or _FRONTMATTER_FIELD.fullmatch(line) for line in preamble)


def _group_str(match: re.Match[str], group: str) -> str:
    value = match.group(group)
    if not isinstance(value, str):
        msg = f"expected regex capture group {group!r} to be str"
        raise TypeError(msg)
    return value


class _SectionBuilder:
    def __init__(self, name: str, line: int, level: int) -> None:
        self.name = name
        self.line = line
        self.level = level
        self.lines: list[ParsedLine] = []
        self.items: list[ParsedItem] = []
        self.blocks: list[ParsedBlock] = []
        self.block: ParsedBlock | None = None
        self.block_lines: list[ParsedLine] = []

    def finish_block(self) -> None:
        if self.block is not None:
            self.blocks.append(
                ParsedBlock(
                    self.block.identifier,
                    self.block.title,
                    self.block.line,
                    tuple(self.block_lines),
                )
            )
        self.block = None
        self.block_lines = []

    def start_block(self, identifier: str, title: str, line: int) -> None:
        self.finish_block()
        self.block = ParsedBlock(identifier, title, line, ())

    def finish(self) -> ParsedSection:
        self.finish_block()
        return ParsedSection(
            self.name,
            self.line,
            self.level,
            tuple(self.lines),
            tuple(self.items),
            tuple(self.blocks),
        )


def parse_markdown_document(
    text: str,
    *,
    allow_nested_headings: bool = False,
) -> tuple[ParsedDocument, list[Diagnostic]]:
    diagnostics: list[Diagnostic] = []
    lines = text.splitlines()
    frontmatter: dict[str, str] = {}
    frontmatter_lines: dict[str, int] = {}
    start, misplaced_frontmatter = _read_frontmatter(
        lines, frontmatter, frontmatter_lines, diagnostics
    )

    sections: list[ParsedSection] = []
    current: _SectionBuilder | None = None
    last_item: ParsedItem | None = None
    item_fields: list[ParsedLine] = []

    def finish_item() -> None:
        nonlocal last_item
        if last_item is not None and current is not None:
            current.items.append(
                ParsedItem(
                    identifier=last_item.identifier,
                    text=last_item.text,
                    line=last_item.line,
                    checked=last_item.checked,
                    fields=tuple(item_fields),
                )
            )
        last_item = None
        item_fields.clear()

    for line_number, line in enumerate(lines[start:], start=start + 1):
        block_heading = _BLOCK_HEADING.fullmatch(line)
        if block_heading is not None and (
            allow_nested_headings or cast("str", block_heading.group("marks")) == "###"
        ):
            finish_item()
            if current is None:
                diagnostics.append(
                    Diagnostic(
                        line_number,
                        None,
                        "MD002",
                        "step blocks must follow a markdown heading",
                    )
                )
                continue
            current.start_block(
                _group_str(block_heading, "identifier"),
                _group_str(block_heading, "title"),
                line_number,
            )
            continue
        heading = _HEADING.fullmatch(line)
        if heading is not None and (
            allow_nested_headings or cast("str", heading.group("marks")) == "##"
        ):
            finish_item()
            if current is not None:
                sections.append(current.finish())
            current = _SectionBuilder(
                _group_str(heading, "name"),
                line_number,
                len(cast("str", heading.group("marks"))),
            )
            continue
        if not line.strip():
            continue
        if current is None:
            if not misplaced_frontmatter:
                diagnostics.append(
                    Diagnostic(
                        line_number,
                        None,
                        "MD002",
                        "content must be inside a '## Heading' section; "
                        + _PARSER_ROUTING_CONSUMER
                        + "; resolve by moving the line into a '## Heading' "
                        "section so the parser can route it to a validator",
                    )
                )
            continue
        if line.startswith("#"):
            diagnostics.append(
                Diagnostic(
                    line_number,
                    current.name,
                    "MD001",
                    "headings must use '## Section' or '### [ID] Title'",
                )
            )
            continue
        item = _ITEM.fullmatch(line)
        if item is not None:
            finish_item()
            current.finish_block()
            checkbox = cast("str | None", item.group("checked"))
            identifier = cast("str", item.group("identifier"))
            item_text = cast("str", item.group("text"))
            last_item = ParsedItem(
                identifier=identifier,
                text=item_text,
                line=line_number,
                checked=None if checkbox is None else checkbox.lower() == "[x]",
            )
            continue
        if current.block is not None:
            current.block_lines.append(ParsedLine(line_number, line.strip()))
            continue
        if line[0].isspace() and last_item is not None:
            item_fields.append(ParsedLine(line_number, line.strip()))
            continue
        finish_item()
        current.lines.append(ParsedLine(line_number, line.strip()))
    finish_item()
    if current is not None:
        sections.append(current.finish())
    return ParsedDocument(frontmatter, frontmatter_lines, tuple(sections)), diagnostics


def stray_line_diagnostic(line: ParsedLine, section: str | None) -> Diagnostic:
    if _LIST_PREFIX.match(line.text) is not None:
        return Diagnostic(
            line.line,
            section,
            "MD003",
            "list items must use '- [ID] text' or '- [ ] [ID] text'",
        )
    return Diagnostic(line.line, section, "MD004", "section content must be a stable-ID list item")


def _parse_frontmatter(
    lines: list[str],
    frontmatter: dict[str, str],
    frontmatter_lines: dict[str, int],
    diagnostics: list[Diagnostic],
) -> int:
    for index in range(1, len(lines)):
        line = lines[index]
        line_number = index + 1
        if line == "---":
            return index + 1
        field = _FRONTMATTER_FIELD.fullmatch(line)
        if field is None:
            diagnostics.append(
                Diagnostic(
                    line_number,
                    None,
                    "MD005",
                    "frontmatter fields must use 'key: value'; "
                    + _PARSER_ROUTING_CONSUMER
                    + "; resolve by rewriting the line as 'key: value' with no "
                    "leading spaces and a single space after the colon so the "
                    "parser can route the field to the validator",
                )
            )
            continue
        key = field.group("key")
        if key in frontmatter:
            diagnostics.append(
                Diagnostic(
                    line_number,
                    None,
                    "MD006",
                    f"duplicate frontmatter field {key!r}; "
                    + _PARSER_ROUTING_CONSUMER
                    + f"; resolve by removing the duplicate {key!r} field so "
                    "the parser can route the remaining value to the validator",
                )
            )
            continue
        frontmatter[key] = field.group("value")
        frontmatter_lines[key] = line_number
    diagnostics.append(
        Diagnostic(
            1,
            None,
            "MD007",
            "repair this first: unterminated frontmatter block; "
            + _PARSER_ROUTING_CONSUMER
            + "; resolve by adding the closing '---' line after the frontmatter "
            "fields so the parser can route the document to the validator",
        )
    )
    return len(lines)


parse_document = parse_markdown_document

__all__ = ["parse_document", "parse_markdown_document", "stray_line_diagnostic"]
