from __future__ import annotations

import errno
import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path


def write_non_ascii_file(root: Path, name: bytes, content: str) -> Path:
    path = root / os.fsdecode(name)
    try:
        path.write_text(content, encoding="utf-8")
    except OSError as error:
        if error.errno != errno.EILSEQ:
            raise
        path = root / name.decode("utf-8", errors="replace")
        path.write_text(content, encoding="utf-8")
    return path
