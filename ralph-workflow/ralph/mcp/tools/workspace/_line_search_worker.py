from __future__ import annotations

import errno
import json
import os
import re
import stat
import sys
from typing import TYPE_CHECKING, BinaryIO, NamedTuple, TypedDict

if TYPE_CHECKING:
    from collections.abc import Iterator

_STDIN = 0
_STDOUT = 1
_BINARY_PROBE_BYTES = 65_536
_BATCH_BYTES = 65_536
_SKIPPED_PART_BYTES = 65_536
_BLOCK_BYTES = 1_000_000
_MAX_LINE_BYTES = 16_000_000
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


class _Block(NamedTuple):
    data: bytes
    is_cut: bool


def _read_blocks(path: str, request: SearchRequest) -> Iterator[_Block]:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as handle:
        status = os.fstat(handle.fileno())
        if not stat.S_ISREG(status.st_mode):
            return
        if not request["named_file"]:
            if status.st_size > request["max_file_bytes"]:
                return
            if b"\0" in handle.read(_BINARY_PROBE_BYTES):
                return
            handle.seek(0)
        while data := handle.read(_BLOCK_BYTES):
            yield _with_whole_last_line(handle, data)


def _with_whole_last_line(handle: BinaryIO, data: bytes) -> _Block:
    if not data.endswith(b"\n"):
        data += handle.readline(_MAX_LINE_BYTES)
    has_nul = False
    is_cut = False
    rest = data
    while not rest.endswith(b"\n") and (rest := handle.readline(_SKIPPED_PART_BYTES)):
        has_nul = has_nul or b"\0" in rest
        is_cut = is_cut or rest != b"\n"
    return _Block(data + b"\0" if has_nul else data, is_cut)


def _lines(data: bytes) -> list[str]:
    lines = data.decode("utf-8", errors="surrogateescape").split("\n")
    if not lines[-1]:
        lines.pop()
    return [line.removesuffix("\r") for line in lines]


def _encoded(text: str) -> bytes:
    return text.encode("utf-8", errors="surrogateescape")


def _search_file(path: str, pattern: re.Pattern[str], request: SearchRequest) -> Iterator[bytes]:
    name = os.fsencode(path)
    before = request["context_before"]
    earlier: list[str] = []
    done = 0
    last_shown = 0
    wanted = 0
    has_match = False
    has_nul = False
    is_incomplete = False
    for block in _read_blocks(path, request):
        is_incomplete = is_incomplete or block.is_cut
        lines = _lines(block.data)
        nul_offset = block.data.find(b"\0")
        end = len(lines) if nul_offset < 0 else block.data.count(b"\n", 0, nul_offset)
        end = 0 if has_nul else end
        has_nul = has_nul or nul_offset >= 0
        starts = {
            index: match.start()
            for index, line in enumerate(lines)
            if (match := pattern.search(line)) is not None
        }
        has_match = has_match or bool(starts)
        shown = set(range(min(end, wanted - done)))
        for index in starts:
            if index < end:
                wanted = done + index + request["context_after"] + 1
                first = max(index - before, last_shown - done, -len(earlier))
                shown.update(range(first, min(end, wanted - done)))
        for index in sorted(shown):
            line = lines[index] if index >= 0 else earlier[index]
            start = starts.get(index)
            place = b"-" if start is None else b":%d:" % (len(_encoded(line[:start])) + 1)
            yield name + b"\0%d" % (done + index + 1) + place + _encoded(line) + b"\n"
            last_shown = done + index + 1
        if has_nul and has_match:
            yield name + b": binary file matches\n"
            break
        done += len(lines)
        earlier = [*earlier, *lines][-before:] if before else []
        while sum(map(len, earlier)) > _MAX_LINE_BYTES:
            earlier.pop(0)
            is_incomplete = True
    if is_incomplete:
        _report(path, "a very long line was not searched or shown to its end")


def _batches(rows: Iterator[bytes]) -> Iterator[bytes]:
    batch: list[bytes] = []
    size = 0
    for row in rows:
        batch.append(row)
        size += len(row)
        if size >= _BATCH_BYTES:
            yield b"".join(batch)
            batch.clear()
            size = 0
    yield b"".join(batch)


def _report(path: str, reason: str | None) -> None:
    print(f"search: {path}: {reason}", file=sys.stderr)


def _answer(output: bytes) -> None:
    while output:
        output = output[os.write(_STDOUT, output) :]


def main() -> None:
    with os.fdopen(_STDIN, "rb", closefd=False) as stdin:
        header, _, listing = stdin.read().partition(b"\n")
    request: SearchRequest = json.loads(header)
    pattern = re.compile(request["pattern"], 0 if request["case_sensitive"] else re.IGNORECASE)
    for path in map(os.fsdecode, filter(None, listing.split(b"\0"))):
        try:
            for batch in _batches(_search_file(path, pattern, request)):
                _answer(batch)
        except BrokenPipeError:
            return
        except OSError as error:
            if error.errno not in _NOT_A_SEARCHABLE_FILE:
                _report(path, error.strerror)


if __name__ == "__main__":
    main()
