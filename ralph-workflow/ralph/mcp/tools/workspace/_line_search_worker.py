from __future__ import annotations

import errno
import json
import os
import re
import stat
import sys
from typing import NamedTuple, TypedDict

_STDIN = 0
_STDOUT = 1
_BINARY_PROBE_BYTES = 65_536
_NOT_A_SEARCHABLE_FILE = frozenset(
    {errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.EINVAL, errno.ENXIO}
)


class SearchRequest(TypedDict):
    pattern: str
    case_sensitive: bool
    context_before: int
    context_after: int
    max_file_bytes: int
    named_file: bool


class _Contents(NamedTuple):
    data: bytes
    nul_offset: int


def _read_text(path: str, request: SearchRequest) -> _Contents | None:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as handle:
        status = os.fstat(handle.fileno())
        if not stat.S_ISREG(status.st_mode) or status.st_size > request["max_file_bytes"]:
            return None
        data = handle.read()
    nul_offset = data.find(b"\0")
    if 0 <= nul_offset < _BINARY_PROBE_BYTES and not request["named_file"]:
        return None
    return _Contents(data, nul_offset)


def _lines(data: bytes) -> list[str]:
    lines = data.decode("utf-8", errors="surrogateescape").split("\n")
    if not lines[-1]:
        lines.pop()
    return [line.removesuffix("\r") for line in lines]


def _encoded(text: str) -> bytes:
    return text.encode("utf-8", errors="surrogateescape")


def _search_file(path: str, pattern: re.Pattern[str], request: SearchRequest) -> list[bytes]:
    contents = _read_text(path, request)
    if contents is None:
        return []
    lines = _lines(contents.data)
    starts = {
        index: match.start()
        for index, line in enumerate(lines)
        if (match := pattern.search(line)) is not None
    }
    if not starts:
        return []
    name = os.fsencode(path)
    searched = len(lines)
    if contents.nul_offset >= 0:
        searched = contents.data.count(b"\n", 0, contents.nul_offset)
    shown = {
        neighbour
        for index in starts
        if index < searched
        for neighbour in range(
            max(0, index - request["context_before"]),
            min(searched, index + request["context_after"] + 1),
        )
    }
    rows: list[bytes] = []
    for index in sorted(shown):
        line = lines[index]
        start = starts.get(index)
        place = b"-" if start is None else b":%d:" % (len(_encoded(line[:start])) + 1)
        rows.append(name + b"\0%d" % (index + 1) + place + _encoded(line) + b"\n")
    if searched < len(lines):
        rows.append(name + b": binary file matches\n")
    return rows


def _answer(output: bytes) -> None:
    while output:
        output = output[os.write(_STDOUT, output) :]


def main() -> None:
    with os.fdopen(_STDIN, "rb", closefd=False) as stdin:
        header, _, listing = stdin.read().partition(b"\n")
    request: SearchRequest = json.loads(header)
    pattern = re.compile(request["pattern"], 0 if request["case_sensitive"] else re.IGNORECASE)
    for entry in listing.split(b"\0"):
        path = os.fsdecode(entry)
        try:
            rows = _search_file(path, pattern, request) if path else []
        except OSError as error:
            if error.errno not in _NOT_A_SEARCHABLE_FILE:
                print(f"search: {path}: {error.strerror}", file=sys.stderr)
            continue
        if rows:
            _answer(b"".join(rows))


if __name__ == "__main__":
    main()
