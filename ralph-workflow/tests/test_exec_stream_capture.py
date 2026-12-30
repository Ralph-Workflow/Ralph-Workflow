from __future__ import annotations

import io
import tracemalloc
from pathlib import Path
from typing import IO

import pytest

from ralph.mcp.tools.exec_stream_capture import FILE_LIMIT_BYTES, StreamCapture
from ralph.workspace.fs import MAX_READ_BYTES

_MEBIBYTE = 1024 * 1024


class _FullDisk(io.BytesIO):
    def write(self, _data: object, /) -> int:
        raise OSError("No space left on device")


def _capture(folder: Path, *chunks: bytes) -> StreamCapture:
    path = folder / "output.txt"
    capture = StreamCapture()
    for chunk in chunks:
        capture.append(chunk, lambda: (path, path.open("wb")))
    return capture


def _content(capture: StreamCapture) -> bytes:
    capture.finish()
    assert capture.path is not None
    return capture.path.read_bytes()


def test_short_output_never_touches_the_disk(tmp_path: Path) -> None:
    capture = _capture(tmp_path, b"x" * 131_072)
    capture.finish()

    assert list(tmp_path.iterdir()) == []
    assert capture.shown_text() == "x" * 131_072


@pytest.mark.parametrize("size", [131_073, 2 * _MEBIBYTE, FILE_LIMIT_BYTES - 2048])
def test_output_up_to_the_limit_is_saved_byte_for_byte(size: int, tmp_path: Path) -> None:
    data = (b"0123456789\n" * (size // 11 + 1))[:size]
    pieces = [data[i : i + 8191] for i in range(0, size, 8191)]
    capture = _capture(tmp_path, *pieces)

    assert _content(capture) == data
    assert "Complete stdout" in capture.reply_text("stdout")


def test_longer_output_keeps_start_and_end_around_a_counted_gap(tmp_path: Path) -> None:
    capture = _capture(tmp_path, b"FIRST\n", *[b"m" * _MEBIBYTE] * 6, b"\nLAST")
    saved = _content(capture)
    before, _, rest = saved.partition(b"\n... [")
    gap, _, after = rest.partition(b"] ...\n")
    missing = 6 * _MEBIBYTE + 11 - len(before) - len(after)
    preview = capture.reply_text("stdout")

    assert len(saved) <= FILE_LIMIT_BYTES
    assert before.startswith(b"FIRST\n")
    assert after.endswith(b"\nLAST")
    assert gap == f"{missing} bytes left out".encode()
    assert f"the {missing} bytes between them are missing" in preview
    assert "omplete" not in preview
    assert "FIRST" in preview
    assert "LAST" in preview


def test_endless_output_keeps_memory_and_file_bounded(tmp_path: Path) -> None:
    chunk = b"y\n" * (_MEBIBYTE // 2)
    tracemalloc.start()
    try:
        capture = _capture(tmp_path, *[chunk] * 40)
        held, _peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert held <= FILE_LIMIT_BYTES
    assert len(_content(capture)) <= FILE_LIMIT_BYTES
    assert capture.total_bytes == 40 * _MEBIBYTE


def test_every_reader_can_read_the_largest_file_whole() -> None:
    assert MAX_READ_BYTES >= FILE_LIMIT_BYTES


@pytest.mark.parametrize("shift", [0, 1, 2])
def test_characters_split_between_chunks_and_at_the_cuts_stay_readable(
    shift: int, tmp_path: Path
) -> None:
    data = b"x" * shift + "€".encode() * (2 * _MEBIBYTE)
    capture = _capture(tmp_path, *[data[i : i + 99_991] for i in range(0, len(data), 99_991)])

    assert "\ufffd" not in _content(capture).decode("utf-8")


@pytest.mark.parametrize("unreadable", [b"\xff", b"\xf0\x9f\x98"])
def test_bytes_that_are_not_text_keep_the_size_and_are_mentioned(
    unreadable: bytes, tmp_path: Path
) -> None:
    data = b"FIRST\n" + unreadable * 200_000
    capture = _capture(tmp_path, *[data[i : i + 8191] for i in range(0, len(data), 8191)])
    saved = _content(capture)
    reply = capture.reply_text("stdout")

    assert len(saved) == len(data)
    assert saved.decode("utf-8").startswith("FIRST\n?")
    assert f"{len(data)} bytes" in reply
    assert "Complete" not in reply
    assert "not valid UTF-8" in reply


def test_short_output_with_unreadable_bytes_says_so(tmp_path: Path) -> None:
    reply = _capture(tmp_path, b"FIRST \xff LAST\n").reply_text("stdout")

    assert reply.startswith("FIRST ? LAST\n")
    assert "not valid UTF-8" in reply


def test_a_replacement_character_the_command_printed_is_ordinary_text(tmp_path: Path) -> None:
    data = "\ufffd".encode() * 100_000
    capture = _capture(tmp_path, *[data[i : i + 8191] for i in range(0, len(data), 8191)])

    assert _content(capture) == data
    assert "Complete stdout" in capture.reply_text("stdout")


def test_a_full_disk_does_not_lose_the_shown_parts(tmp_path: Path) -> None:
    path = tmp_path / "ralph-exec-x.txt"
    path.write_bytes(b"")
    full_disk: IO[bytes] = _FullDisk()
    capture = StreamCapture()
    for chunk in (b"FIRST\n", b"x" * 200_000, b"\nLAST"):
        capture.append(chunk, lambda: (path, full_disk))
    capture.finish()
    preview = capture.reply_text("stderr")

    assert not path.exists()
    assert capture.path is None
    assert "could not be saved" in preview
    assert "No space left on device" in preview
    assert "FIRST" in preview
    assert "LAST" in preview
