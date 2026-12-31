from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from ralph.executor.process import ProcessResult, ProcessRunOptions
from ralph.mcp.tools.workspace import handle_media_capture

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    type Script = Callable[[Path, Mapping[str, str]], int]


def capture_without_processes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, scripts: Mapping[str, Script]
) -> None:
    def run(
        command: str, args: Sequence[str] = (), *, options: ProcessRunOptions | None = None
    ) -> ProcessResult:
        assert options is not None and options.cwd is not None and options.env is not None
        root = Path(options.cwd)
        if not root.is_relative_to(tmp_path):
            pytest.fail(f"a capture outside the folder of this test: {root}")
        text = (root / "capture.sh").read_text()
        if (command, args[0]) != ("sh", "capture.sh") or text not in scripts:
            pytest.fail(f"no stand-in for {command} {args}: {text}")
        try:
            return ProcessResult((command, *args), scripts[text](root, options.env), "", "")
        except OSError as exc:
            return ProcessResult((command, *args), 2, "", str(exc))

    monkeypatch.setattr(
        "ralph.mcp.tools.workspace._media_capture.handle_media_capture",
        partial(handle_media_capture, executor=run),
    )


def copy_page(root: Path, env: Mapping[str, str]) -> int:
    (root / env["RALPH_CAPTURE_OUTPUT"]).write_bytes((root / "page.png").read_bytes())
    return 0
