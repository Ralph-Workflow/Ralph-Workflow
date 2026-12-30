from __future__ import annotations

import io
import json
import os
import runpy
from pathlib import Path
from typing import TYPE_CHECKING, Self

from ralph.mcp.tools import workspace

if TYPE_CHECKING:
    import pytest

_WORKER = Path(workspace.__file__).with_name("_line_search_worker.py")
_REQUEST = {
    "pattern": "needle",
    "case_sensitive": True,
    "context_before": 3,
    "context_after": 3,
    "max_file_bytes": 5,
    "named_file": True,
}
_LONGEST_KEPT_PART = 16_000_000
_PARTS = 300


class _EndlessLine:
    def __init__(self, descriptor: int) -> None:
        self._descriptor = descriptor
        self.asked: list[int] = []

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        os.close(self._descriptor)

    def fileno(self) -> int:
        return self._descriptor

    def read(self, limit: int) -> bytes:
        return self.readline(limit)

    def readline(self, limit: int) -> bytes:
        self.asked.append(limit)
        return b"needle".ljust(limit, b"x") if len(self.asked) <= _PARTS else b""


def test_an_endless_line_is_read_in_bounded_parts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    file = tmp_path / "a"
    file.write_text("larger than max_file_bytes")
    request = f"{json.dumps(_REQUEST)}\n{file}".encode()
    opened: list[_EndlessLine] = []

    def fake_fdopen(descriptor: int, _mode: str, *, closefd: bool = True) -> object:
        if not closefd:
            return io.BytesIO(request)
        opened.append(_EndlessLine(descriptor))
        return opened[-1]

    main = runpy.run_path(str(_WORKER))["main"]
    monkeypatch.setattr(os, "fdopen", fake_fdopen)
    main()

    output, errors = capfd.readouterr()
    block, skipped = 1_000_000, 65_536
    assert opened[0].asked == [
        block,
        _LONGEST_KEPT_PART,
        *[skipped] * (_PARTS - 1),
        block,
    ]
    assert len(output) < _LONGEST_KEPT_PART + 1_001_000
    assert "a very long line was not searched or shown to its end" in errors
