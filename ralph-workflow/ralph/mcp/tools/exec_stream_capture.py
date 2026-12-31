from __future__ import annotations

import codecs
import contextlib
from typing import IO, TYPE_CHECKING, Final

from ralph.mcp.tools._exec_resource_uri import MAX_READ_BYTES
from ralph.mcp.tools.client_tool_names import client_tool_name
from ralph.mcp.tools.names import EXEC_TOOL

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

FILE_LIMIT_BYTES: Final[int] = MAX_READ_BYTES
_KEPT_PART_BYTES: Final[int] = FILE_LIMIT_BYTES // 2 - 1024
_SHOWN_PART_BYTES: Final[int] = 65_536
_MEMORY_ONLY_BYTES: Final[int] = 2 * _SHOWN_PART_BYTES
_PREVIEW_PART_CHARS: Final[int] = 8 * 1024
_PREVIEW_WHOLE_CHARS: Final[int] = 2 * _PREVIEW_PART_CHARS

_STILL_OPEN: Final[str] = (
    "The command ended, but this output was still open, so output printed later may be missing."
)

_REPLACED_BYTES: Final[str] = "Each byte that was not valid UTF-8 was replaced by a question mark."


def _gap(missing_bytes: int) -> bytes:
    return f"\n... [{missing_bytes} bytes left out] ...\n".encode()


class StreamCapture:
    __slots__ = (
        "_closed",
        "_decoder",
        "_end",
        "_file",
        "_file_takes_more",
        "_has_replaced_bytes",
        "_kept",
        "_start",
        "_still_open",
        "_text_bytes",
        "_write_error",
        "_written",
        "path",
        "total_bytes",
    )

    def __init__(self) -> None:
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="surrogateescape")
        self._start = bytearray()
        self._end = bytearray()
        self._file: IO[bytes] | None = None
        self._file_takes_more = True
        self._write_error: str | None = None
        self._written = 0
        self._text_bytes = 0
        self._kept: tuple[int, int] | None = None
        self._closed = False
        self._has_replaced_bytes = False
        self._still_open = False
        self.path: Path | None = None
        self.total_bytes = 0

    @property
    def is_long(self) -> bool:
        return self._text_bytes > _MEMORY_ONLY_BYTES

    @property
    def fits_preview(self) -> bool:
        return self._text_bytes <= _PREVIEW_WHOLE_CHARS

    def append(self, chunk: bytes, open_file: Callable[[], tuple[Path, IO[bytes]]]) -> None:
        if self._closed:
            return
        self.total_bytes += len(chunk)
        self._keep(self._readable(self._decoder.decode(chunk)))
        if self.is_long:
            self.ensure_file(open_file)

    def _readable(self, text: str) -> bytes:
        try:
            return text.encode("utf-8")
        except UnicodeEncodeError:
            self._has_replaced_bytes = True
            return text.encode("utf-8", errors="replace")

    def _keep(self, data: bytes) -> None:
        room = _SHOWN_PART_BYTES - len(self._start)
        self._start += data[:room]
        self._end += data[room:]
        self._text_bytes += len(data)
        if len(self._end) > _KEPT_PART_BYTES + _KEPT_PART_BYTES // 4:
            del self._end[:-_KEPT_PART_BYTES]
        self._write_start(data)

    def ensure_file(self, open_file: Callable[[], tuple[Path, IO[bytes]]]) -> None:
        if self.path is not None or self._write_error is not None:
            return
        try:
            self.path, self._file = open_file()
        except OSError as error:
            self._write_error = str(error)
            return
        self._write_start(bytes(self._start + self._end))

    def _write_start(self, data: bytes) -> None:
        if self._file is None or not self._file_takes_more:
            return
        room = _KEPT_PART_BYTES - self._written
        if len(data) > room:
            self._file_takes_more = False
            data = data[:room].decode("utf-8", errors="ignore").encode("utf-8")
        self._write(data)

    def _write(self, data: bytes) -> None:
        if self._file is None or not data:
            return
        try:
            self._file.write(data)
        except OSError as error:
            self._give_up_file(error)
            return
        self._written += len(data)

    def _give_up_file(self, error: OSError) -> None:
        self._write_error = str(error)
        if self._file is not None:
            with contextlib.suppress(OSError):
                self._file.close()
        if self.path is not None:
            with contextlib.suppress(OSError):
                self.path.unlink()
        self._file = None
        self.path = None

    def flush(self) -> None:
        if self._file is None:
            return
        try:
            self._file.flush()
        except OSError as error:
            self._give_up_file(error)

    def finish(self, *, still_open: bool = False) -> None:
        if self._closed:
            return
        self._still_open = still_open
        self._keep(self._readable(self._decoder.decode(b"", final=True)))
        self._closed = True
        if self._file is None:
            return
        unwritten = self._text_bytes - self._written
        if unwritten <= _KEPT_PART_BYTES:
            self._write(bytes(self._end[len(self._end) - unwritten :]))
        else:
            self._write_end_after_gap()
        self.flush()
        if self._file is not None:
            self._file.close()
            self._file = None
        del self._end[:-_SHOWN_PART_BYTES]

    def _write_end_after_gap(self) -> None:
        end = bytes(self._end[-_KEPT_PART_BYTES:]).decode("utf-8", errors="ignore").encode("utf-8")
        start_bytes = self._written
        self._kept = (start_bytes, len(end))
        self._write(_gap(self._text_bytes - start_bytes - len(end)) + end)

    def shown_text(self) -> str:
        if not self.is_long:
            return bytes(self._start + self._end).decode("utf-8", errors="replace")
        end = bytes(self._end[-_SHOWN_PART_BYTES:])
        gap = _gap(self._text_bytes - len(self._start) - len(end))
        return (bytes(self._start) + gap + end).decode("utf-8", errors="replace")

    def reply_text(self, name: str) -> str:
        if self.path is None and self._write_error is None:
            notes = ((_STILL_OPEN, self._still_open), (_REPLACED_BYTES, self._has_replaced_bytes))
            said = "".join(f"\n[{note}]\n" for note, applies in notes if applies)
            return self.shown_text() + said
        start = bytes(self._start).decode("utf-8", errors="ignore")[:_PREVIEW_PART_CHARS]
        window = 4 * _PREVIEW_PART_CHARS
        end = bytes((self._start + self._end[-window:])[-window:]).decode("utf-8", errors="ignore")
        return (
            f"{self._describe(name)}\n"
            f"--- START of {name} ---\n{start}\n"
            f"--- END of {name} ---\n{end[-_PREVIEW_PART_CHARS:]}"
        )

    def _describe(self, name: str) -> str:
        size = f"{self._text_bytes} bytes"
        if self._write_error is not None:
            return (
                f"{size}, too long to show here, and it could not be saved to a file "
                f"({self._write_error}). Only the start and the end below are left."
            )
        advice = (
            f"Read it with the read tools or `{client_tool_name(EXEC_TOOL)}`, "
            f"e.g. `tail -n 200 {self.path}`."
        )
        if not self._closed:
            return (
                f"{size} so far, too long to show here. The first {self._written} bytes are "
                f"already in: {self.path}\nThe rest is added when the command ends."
            )
        if self._still_open:
            advice = f"{advice}\n{_STILL_OPEN}"
        if self._has_replaced_bytes:
            advice = f"{advice}\n{_REPLACED_BYTES}"
        if self._kept is None and (self._still_open or self._has_replaced_bytes):
            return f"{size}, too long to show here. Saved {name}: {self.path}\n{advice}"
        if self._kept is None:
            return f"{size}, too long to show here. Complete {name}: {self.path}\n{advice}"
        start, end = self._kept
        return (
            f"{size}, too long to keep. The file holds the first {start} and the last {end} bytes; "
            f"the {self._text_bytes - start - end} bytes between them are missing: "
            f"{self.path}\n{advice}"
        )


__all__ = ["FILE_LIMIT_BYTES", "StreamCapture"]
